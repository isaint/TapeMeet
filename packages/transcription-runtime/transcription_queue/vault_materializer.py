"""Materialize a committed meeting-journal cutoff into the Vault note.

The Vault note is the source of truth for *the user's own writing*; the journal
is the source of truth for *what the runtime observed*. Those two authorities
share one file, so the only safe way to publish a cutoff is a genuine
three-way merge:

``base``
    the section bodies the runtime last materialized for this meeting. They are
    persisted in ``materialization.json`` next to the journal **and** embedded
    in the committed snapshot's ``base_state``, so the merge base survives a
    restart and is recoverable from the commit chain alone.

``ours``
    whatever is on disk right now, which may contain arbitrary user edits.

``theirs``
    the freshly rendered content for the new cutoff.

Runtime-owned content lives inside explicit ``<!-- aimeetings:begin section=X
meeting=Y -->`` / ``<!-- aimeetings:end section=X meeting=Y -->`` markers. The
meeting id is part of the marker because several meetings may legitimately
publish into one document (an ``existing_file`` daily note); a region owned by
another meeting is opaque user content to this one. Everything outside the
markers of *this* meeting is user-authored and is copied through verbatim, in
order -- byte for byte, including exotic Unicode line separators. Inside them
the runtime converges to ``theirs`` -- but only when ``ours`` still equals
``base``. When the user edited inside a runtime region the merge is genuinely
ambiguous, so nothing is guessed: the user's version is lifted *out* of the
runtime region into a preserved, user-owned block marked with an Obsidian
callout, and the runtime region is then regenerated. Nothing is discarded and
the same conflict is never reported twice, because the preserved block is
ordinary user content from that moment on.
"""

from __future__ import annotations

import json
import posixpath
import re
import threading
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path, PurePosixPath
from typing import Any, Callable, Iterable, Mapping, Sequence

from . import entity_links, note_targets, person_identity
from .core import _person_ref
from .io_lock import SingleInstanceLock
from .meeting_journal import (
    JournalValidationError,
    MeetingJournal,
    atomic_write_text,
    canonical_json_text,
)
from .note_targets import NoteTarget, NoteTargetError, backup, confine, note_digest
from .person_identity import PersonDirectory, SpeakerIdentity

MATERIALIZATION_FILE = "materialization.json"
MATERIALIZATION_LOCK_FILE = "materialize.lock"
MATERIALIZATION_VERSION = 1
_MATERIALIZATION_NAMESPACE = re.compile(r"^[a-z][a-z0-9_-]{0,31}$")

# Canonical order of runtime-owned sections. A section absent from a render is
# simply not emitted; the order here is what decides where a newly appearing
# section is spliced into a note that already has some of the others.
#
# `summary` sits after `actions` and before `captions`: the conclusion belongs
# with the decisions it summarises, and above the two raw-text sections a
# reader would otherwise have to scroll past to reach it. A summary nobody
# scrolls to is a summary nobody reads.
#
# `inbox` is last because it never shares a note with the others: it renders
# into a day page, where the meeting sections have nothing to say. It is in
# this list rather than in a list of its own so that inbox pages get the same
# marker discipline, three-way merge and conflict preservation -- a capture
# path that wrote outside the merge would be a second uncontrolled writer, the
# defect this module exists to prevent.
# `appearances` belongs to person notes and `inbox` to the quick-note inbox; neither
# is ever emitted for a meeting. They are listed here anyway because
# `_section_index` -- which decides where a reinstated region is spliced back in
# -- reads this tuple, and a name missing from it sorts to the end, so a region
# the user deleted would come back somewhere other than where it was.
SECTION_ORDER = (
    "meta", "media", "appearances", "participants", "context", "actions", "summary",
    "captions", "transcript", "inbox",
)

MARKER_NAMESPACE = "aimeetings"
_MARKER_OPEN = f"<!-- {MARKER_NAMESPACE}:"
# Text that came from a meeting (or from the user) is quoted before it is
# rendered, so no transcript line can ever forge a region boundary.
_MARKER_QUOTED = f"<!-- {MARKER_NAMESPACE}-quoted:"
_SECTION_NAME = r"[a-z][a-z0-9_-]{0,31}"
# Journal meeting ids are validated UUID4s; the pattern stays a little wider so
# a marker is recognised (and therefore owned) rather than silently ignored.
_MEETING_REF = r"[A-Za-z0-9._:-]{1,128}"
# A region names *what owns it*, and two things do: a meeting journal, and a
# person. Both refs are UUID4s, so the keyword is the only thing that says which
# -- a person note reading `meeting=<uuid>` would send anyone debugging it to a
# journal that has nothing to do with the note they are looking at. Recognition
# accepts either keyword because ownership is decided by the ref; only rendering
# has to choose.
OWNER_KEYS = ("meeting", "person")
_OWNER_KEY = r"(?:meeting|person)"
_BEGIN_RE = re.compile(
    rf"^<!-- {MARKER_NAMESPACE}:begin section=({_SECTION_NAME}) "
    rf"{_OWNER_KEY}=({_MEETING_REF}) -->$"
)
_END_RE = re.compile(
    rf"^<!-- {MARKER_NAMESPACE}:end section=({_SECTION_NAME}) "
    rf"{_OWNER_KEY}=({_MEETING_REF}) -->$"
)

_RECORD_KEYS = {
    "version",
    "meeting_id",
    "cutoff_seq",
    "commit_revision",
    "head_hash",
    "note_path",
    "note_sha256",
    "sections",
}

_CONTEXT_LABELS = {
    "quick_note": "速记",
    # Machine-extracted, and labelled as such. A reader scanning the note has to
    # be able to tell a line someone typed from a line an OCR pass guessed at,
    # because only one of them was checked by a human before it was written down.
    "ocr_note": "截图识别",
    "decision": "决定",
    "question": "疑问",
    "highlight": "重点",
    "participant_change": "参会变动",
}

_PARTICIPANT_ACTION_LABELS = {
    "expected": "日历受邀（待确认出席）",
    "observed": "会议应用中可见（待确认身份）",
    "joined": "加入会议",
    "left": "离开会议",
    "confirmed": "确认为参会人",
}

_METHOD_LABELS = {
    "voiceprint": "声纹",
    "manual": "人工",
    "diarization": "分轨",
}

CONTEXT_EVENT_TYPE = "meeting_context"
QUICK_NOTE_EVENT_TYPE = "quick_note_capture"
CAPTION_EVENT_TYPE = "live_caption"
TRANSCRIPT_EVENT_TYPE = "final_transcript_segment"
PUBLISHED_TRANSCRIPT_EVENT_TYPE = "published_transcript"
SUMMARY_EVENT_TYPE = "ai_summary_ready"
PUBLISHED_AUDIO_EVENT_TYPE = "published_audio"

_LOCKS: dict[Path, threading.RLock] = {}
_LOCKS_GUARD = threading.Lock()


class MaterializationError(RuntimeError):
    """Base class for Vault materialization failures."""


class MaterializationValidationError(MaterializationError):
    """The request itself is invalid (bad cutoff, unusable note path)."""


class MaterializationOrderError(MaterializationError):
    """A cutoff older than the one already materialized was replayed."""


class MaterializationForkError(MaterializationError):
    """The journal no longer contains the history we last materialized."""


class MaterializationStateError(MaterializationError):
    """The on-disk materialization record cannot be trusted."""


class MaterializationNoteError(MaterializationError):
    """The note's runtime markers are malformed, so a merge base is unknowable."""


class MaterializationLockedError(MaterializationError):
    """Another writer is materializing this meeting's note right now."""


@dataclass(frozen=True)
class _Block:
    kind: str  # "user" or "section"
    text: str
    name: str = ""


@dataclass(frozen=True)
class MergeResult:
    text: str
    conflicts: list[str] = field(default_factory=list)
    reinstated: list[str] = field(default_factory=list)


# --- small helpers ----------------------------------------------------------

def _quote_markers(text: str) -> str:
    """Neutralize any region boundary hiding inside untrusted text."""
    return text.replace(_MARKER_OPEN, _MARKER_QUOTED)


def _one_line(value: Any) -> str:
    if not isinstance(value, str):
        return ""
    return _quote_markers(" ".join(value.split()))


def _untrusted_markdown_text(value: Any) -> str:
    """Visible OCR text with link/embed/HTML syntax made inert."""
    return re.sub(r"([\\!\[\]\(\)<>])", r"\\\1", _one_line(value))


def _timecode(value: Any) -> str:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        return "00:00:00"
    seconds, _ = divmod(value, 1000)
    hours, remainder = divmod(seconds, 3600)
    minutes, seconds = divmod(remainder, 60)
    return f"{hours:02d}:{minutes:02d}:{seconds:02d}"


def _speaker(value: Any) -> str:
    tag = _one_line(value)
    return tag if re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}", tag or "") else ""


def _person_link(name: str, target: NoteTarget) -> str:
    """A person reference in the target's dialect, safe to place in a region.

    ``_person_ref`` is the vault's existing convention (it is what the batch
    transcript path already writes), so reusing it is what keeps the meeting
    note's ``[[张三]]`` addressing the same note the person profile does. It
    strips link-unsafe characters but knows nothing about region markers, and a
    person note's filename can legally contain ``<!-- aimeetings:`` -- so the
    result is quoted here as well. A forged boundary would let a filename
    truncate the runtime region and swallow the user's text below it.
    """
    return _quote_markers(_person_ref(name, target))


def _confirmed_flag(value: Any) -> bool:
    return isinstance(value, str) and value.strip().lower() == "true"


def _section_index(name: str) -> int:
    return SECTION_ORDER.index(name) if name in SECTION_ORDER else len(SECTION_ORDER)


def is_section_begin(line: str) -> bool:
    """True for a runtime region opener, so callers can tell ours from theirs.

    Exported because "is this heading inside a region we own" is a question
    other modules genuinely have to answer -- counting hand-appended headings
    left behind by an older writer, for one -- and the alternative is each of
    them re-deriving the marker syntax and drifting from it.
    """
    return _BEGIN_RE.fullmatch(line) is not None


def is_section_end(line: str) -> bool:
    return _END_RE.fullmatch(line) is not None


def _lock_for(path: Path) -> threading.RLock:
    with _LOCKS_GUARD:
        lock = _LOCKS.get(path)
        if lock is None:
            lock = threading.RLock()
            _LOCKS[path] = lock
        return lock


# --- rendering --------------------------------------------------------------

def _render_meta(meeting_id: str, *, kind: str = "meeting") -> str:
    # The banner names what the page actually is. An inbox page carrying "会议
    # 记录" would tell the user this day was a meeting, which it was not, and a
    # provenance banner that misstates provenance is worse than none.
    title = "AIMeetings 速记收件箱" if kind == "inbox" else "AIMeetings 会议记录"
    return "\n".join([
        f"<!-- {MARKER_NAMESPACE}:meeting id={meeting_id} -->",
        f"> [!info] {title}",
        f"> 带 `{MARKER_NAMESPACE}` 标记的区块由运行时维护，下次同步会被覆盖；",
        "> 标记之外的内容属于你，运行时永远不会改写。",
    ])


def _context_rows(
    events: Sequence[Mapping[str, Any]]
) -> list[tuple[int | None, int, str, dict, tuple[int, int] | None]]:
    """Context events in reading order, offset kept as ``None`` when absent.

    ``None`` rather than ``0``: a note captured before recording started has no
    position in the media, and a zero is indistinguishable from a note genuinely
    taken at the top of the recording. It also used to sort every untimed note
    above every measured one, which put the quick notes a user typed in the
    first minute of a meeting after ones they typed at the end.
    """
    rows: list[
        tuple[int | None, int, str, dict, tuple[int, int] | None]
    ] = []
    for event in events:
        if event.get("event_type") != CONTEXT_EVENT_TYPE:
            continue
        payload = event.get("payload")
        if not isinstance(payload, Mapping):
            continue
        kind = payload.get("kind")
        if not isinstance(kind, str):
            continue
        body = payload.get("payload")
        body = dict(body) if isinstance(body, Mapping) else {}
        offset = payload.get("media_offset_ms")
        offset = (
            offset
            if isinstance(offset, int)
            and not isinstance(offset, bool)
            and offset >= 0
            else None
        )
        start, end = payload.get("range_start_ms"), payload.get("range_end_ms")
        range_ = (
            (start, end)
            if isinstance(start, int)
            and not isinstance(start, bool)
            and start >= 0
            and isinstance(end, int)
            and not isinstance(end, bool)
            and end >= start
            else None
        )
        position = offset if offset is not None else (
            range_[0] if range_ is not None else None
        )
        rows.append((position, event.get("seq", 0), kind, body, range_))
    # Untimed rows sort last, then by seq, so they land in capture order after
    # everything that has a measured position instead of ahead of it.
    rows.sort(key=lambda row: (row[0] is None, row[0] or 0, row[1]))
    return rows


def _participant_change_text(
    body: Mapping[str, Any], target: NoteTarget, people: PersonDirectory
) -> str:
    """Render a roster mutation without inventing person links.

    A participant change can carry a ``person_id`` when the app matched the
    vault roster, but a backlink is only drawn after a human confirmation and
    only if that id still resolves to a person note. Otherwise the display name
    remains plain text: visible, useful, and not a false profile backlink.
    """
    fallback = _one_line(body.get("text"))
    name = _one_line(body.get("person_name")) or fallback
    if not name:
        return ""
    action = _one_line(body.get("action"))
    # The action name is not authority. Older/malformed clients can emit
    # `action=confirmed`; only the explicit boolean plus a resolvable person_id
    # may create a backlink into a person's note.
    confirmed = _confirmed_flag(body.get("confirmed_by_human"))
    if confirmed:
        linked_name = people.name_for(body.get("person_id"))
        if linked_name:
            name = _person_link(linked_name, target)
    label = _PARTICIPANT_ACTION_LABELS.get(action)
    if label:
        return f"{name} {label}"
    return fallback or name


def _screenshot_embed(
    body: Mapping[str, Any],
    target: NoteTarget,
    note_relative_path: str,
) -> str:
    """A locally-stored screenshot reference, never arbitrary Markdown.

    The client writes only a basename into the closed QuickNote contract. Build
    the dialect-specific embed here so OCR text cannot inject its own wikilink,
    path traversal, or attachment directory.
    """
    attachment = body.get("attachment")
    if not isinstance(attachment, Mapping):
        return ""
    name = attachment.get("name")
    if (not isinstance(name, str)
            or not re.fullmatch(
                r"aimeetings-screenshot-[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-"
                r"[89ab][0-9a-f]{3}-[0-9a-f]{12}\.png", name)):
        return ""
    relative = f"{target.attachments_dir.rstrip('/')}/{name}"
    if target.dialect != "obsidian" and note_relative_path:
        note_parent = PurePosixPath(note_relative_path).parent.as_posix()
        relative = posixpath.relpath(relative, start=note_parent)
    return note_targets.embed(target, relative)


def _render_context(
    events: Sequence[Mapping[str, Any]],
    target: NoteTarget,
    people: PersonDirectory,
    links: entity_links.EntityIndex,
    note_relative_path: str = "",
) -> str:
    lines: list[str] = []
    for offset, _seq, kind, body, range_ in _context_rows(events):
        if kind == "action_item":
            continue
        if kind == "participant_change":
            text = _participant_change_text(body, target, people)
        elif kind == "ocr_note":
            text = _untrusted_markdown_text(body.get("text"))
        else:
            text = _one_line(body.get("text"))
        if not text:
            continue
        if kind not in {"participant_change", "ocr_note"}:
            # A roster line already resolved its own person; only free prose
            # still needs mentions turned into backlinks.
            text = entity_links.linkify(text, links, target)
        if kind == "ocr_note":
            embed = _screenshot_embed(body, target, note_relative_path)
            if embed:
                text = f"{embed} {text}"
        label = _CONTEXT_LABELS.get(kind, _one_line(kind) or "记录")
        if range_ is not None:
            stamp = f"`{_timecode(range_[0])}–{_timecode(range_[1])}` "
        else:
            stamp = f"`{_timecode(offset)}` " if offset is not None else ""
        lines.append(f"- {stamp}**{label}** {text}")
    if not lines:
        return ""
    return "\n".join(["## 会议记录", ""] + lines)


def _render_participants(
    identities: Mapping[str, SpeakerIdentity],
    events: Sequence[Mapping[str, Any]],
    target: NoteTarget,
    people: PersonDirectory,
) -> str:
    """Who was in the room, split by whether a human vouched for the link.

    The pending list exists because the alternative to showing an unconfirmed
    guess is hiding it, and a hidden guess is never corrected. It names the
    proposed person in plain text -- deliberately not as a link, so an unwatched
    machine guess can never appear in that person's backlinks.
    """
    confirmed = person_identity.confirmed_identities(identities)
    pending = [
        identity for identity in person_identity.pending_identities(identities)
        if identity.name
    ]
    roster: dict[str, tuple[str, str, Mapping[str, Any]]] = {}
    for _offset, _seq, kind, body, _range in _context_rows(events):
        if kind != "participant_change":
            continue
        name = _one_line(body.get("person_name")) or _one_line(body.get("text"))
        if not name:
            continue
        key = name.casefold()
        action = _one_line(body.get("action"))
        if action == "left":
            roster.pop(key, None)
        else:
            roster[key] = (name, action, body)

    identity_names = {
        identity.name.casefold()
        for identity in [*confirmed, *pending]
        if identity.name
    }
    roster_rows = [
        row for key, row in roster.items()
        if key not in identity_names
    ]
    if not confirmed and not pending and not roster_rows:
        return ""
    lines = ["## 参会人", ""]
    for identity in confirmed:
        lines.append(f"- {_person_link(identity.name, target)}"
                     f"（`{_one_line(identity.speaker_tag)}`）")
    for identity in pending:
        lines.append(
            f"- `{_one_line(identity.speaker_tag)}` · "
            f"{_METHOD_LABELS.get(identity.method, identity.method)}推测："
            f"{_one_line(identity.name)}（待确认）"
        )
    for name, action, body in roster_rows:
        explicit_confirmation = _confirmed_flag(body.get("confirmed_by_human"))
        linked_name = people.name_for(body.get("person_id")) if explicit_confirmation else None
        rendered_name = _person_link(linked_name, target) if linked_name else name
        label = _PARTICIPANT_ACTION_LABELS.get(action, "名册记录（待确认）")
        lines.append(f"- {rendered_name}（{label}）")
    return "\n".join(lines)


def _render_actions(
    events: Sequence[Mapping[str, Any]],
    target: NoteTarget,
    links: entity_links.EntityIndex,
) -> str:
    lines: list[str] = []
    for _offset, _seq, kind, body, _range in _context_rows(events):
        if kind != "action_item":
            continue
        text = _one_line(body.get("text"))
        if not text:
            continue
        text = entity_links.linkify(text, links, target)
        owner = _one_line(body.get("owner"))
        due = _one_line(body.get("due"))
        if owner or due:
            # `_person_ref` is what turns an owner into `[[张三]]`, the form the
            # Obsidian Tasks plugin and the person profile's backlinks both
            # expect. It leaves a bare diarisation label (`Speaker 2`) unlinked
            # and collapses an empty owner to the vault's `[[TBD]]` convention.
            lines.append(note_targets.task(
                target, text, _person_link(owner, target), due or "TBD"))
        elif target.dialect == "logseq":
            lines.append(f"- TODO {text}")
        else:
            lines.append(f"- [ ] {text}")
    if not lines:
        return ""
    return "\n".join(["## 待办事项", ""] + lines)


def _latest_by_segment(
    events: Sequence[Mapping[str, Any]],
    event_type: str | Sequence[str],
    revision_key: str | None,
) -> list[tuple[int | None, str, Mapping[str, Any]]]:
    """Keep one record per ``segment_id``: the highest revision, then latest seq.

    A caption stream emits the same segment repeatedly as the provider refines
    it, so rendering every revision would put half-sentences in the note.
    """
    best: dict[str, tuple[int, int, Mapping[str, Any]]] = {}
    wanted = {event_type} if isinstance(event_type, str) else set(event_type)
    for event in events:
        if event.get("event_type") not in wanted:
            continue
        payload = event.get("payload")
        if not isinstance(payload, Mapping):
            continue
        segment = payload.get("segment_id")
        if not isinstance(segment, str) or not segment:
            continue
        revision = payload.get(revision_key) if revision_key else 0
        if isinstance(revision, bool) or not isinstance(revision, int):
            revision = 0
        seq = event.get("seq", 0)
        current = best.get(segment)
        if current is None or (revision, seq) >= (current[0], current[1]):
            best[segment] = (revision, seq, payload)
    rows: list[tuple[int | None, str, Mapping[str, Any]]] = []
    for segment, (_revision, _seq, payload) in best.items():
        offset = payload.get("media_offset_ms", payload.get("start_ms"))
        offset = (
            offset
            if isinstance(offset, int) and not isinstance(offset, bool) and offset >= 0
            else None
        )
        rows.append((offset, segment, payload))
    rows.sort(key=lambda row: (row[0] is None, row[0] or 0, row[1]))
    return rows


def _render_line(
    offset: int | None,
    payload: Mapping[str, Any],
    identities: Mapping[str, SpeakerIdentity],
    target: NoteTarget,
) -> str:
    """One spoken line, attributed to a person only when a human said so.

    An unresolved or merely-proposed speaker keeps its bare session-local tag.
    That is deliberately worse-looking than a name: the tag is honest about
    what is known, and it is the thing the user clicks "确认" on.
    """
    text = _one_line(payload.get("text"))
    if not text:
        return ""
    tag = _speaker(payload.get("speaker_tag"))
    if not tag:
        return f"- {text}" if offset is None else f"- `{_timecode(offset)}` {text}"
    identity = identities.get(tag)
    label = _person_link(identity.name, target) if identity and identity.linkable else tag
    prefix = "" if offset is None else f"`{_timecode(offset)}` "
    return f"- {prefix}**{label}** {text}"


def _render_captions(
    events: Sequence[Mapping[str, Any]],
    identities: Mapping[str, SpeakerIdentity],
    target: NoteTarget,
) -> str:
    lines = [
        line
        for offset, _segment, payload in _latest_by_segment(
            events, CAPTION_EVENT_TYPE, "revision"
        )
        if (line := _render_line(offset, payload, identities, target))
    ]
    if not lines:
        return ""
    return "\n".join([
        "## 实时字幕（临时）",
        "",
        "> [!note] 以下是实时字幕，属于临时的参考文本，不是正式转录记录。",
        "",
    ] + lines)


def _render_transcript(
    events: Sequence[Mapping[str, Any]],
    identities: Mapping[str, SpeakerIdentity],
    target: NoteTarget,
) -> str:
    lines = [
        line
        for offset, _segment, payload in _latest_by_segment(
            events, (TRANSCRIPT_EVENT_TYPE, PUBLISHED_TRANSCRIPT_EVENT_TYPE), None
        )
        if (line := _render_line(offset, payload, identities, target))
    ]
    if not lines:
        return ""
    return "\n".join(["## 转录（正式）", ""] + lines)


def _summary_body(events: Sequence[Mapping[str, Any]]) -> Mapping[str, Any] | None:
    """The one summary a note shows: highest revision, then latest arrival.

    A meeting can be re-summarised with a different template or after a longer
    recording, and every attempt stays on the timeline. Rendering all of them
    would stack contradictory conclusions in the note, and rendering the last
    *appended* one would let journal arrival order decide which conclusion the
    user reads. Revision is the total order the producer promises; seq only
    breaks ties.
    """
    best: tuple[int, int, Mapping[str, Any]] | None = None
    for event in events:
        if event.get("event_type") != SUMMARY_EVENT_TYPE:
            continue
        payload = event.get("payload")
        if not isinstance(payload, Mapping):
            continue
        if payload.get("approved_by_human") is not True:
            # The contract makes this a const, so a payload without it came
            # from something that is not the approval path. An unreviewed
            # draft has one legitimate home and it is not the vault.
            continue
        markdown = payload.get("markdown")
        if not isinstance(markdown, str) or not markdown.strip():
            continue
        revision = payload.get("revision")
        if isinstance(revision, bool) or not isinstance(revision, int):
            revision = 0
        seq = event.get("seq", 0)
        seq = seq if isinstance(seq, int) and not isinstance(seq, bool) else 0
        if best is None or (revision, seq) >= (best[0], best[1]):
            best = (revision, seq, payload)
    return None if best is None else best[2]


def _summary_provenance(payload: Mapping[str, Any]) -> str:
    """What the summary was made of, in the note, next to the summary.

    A summary is the one runtime-owned region a reader is likely to quote
    elsewhere, and by the time they do, "which model wrote this and did it
    actually see the transcript" is unrecoverable. Rendering the counts makes
    the merge claim -- 会中速记 plus 转录 -- checkable by eye: a summary
    reporting zero of both was compiled from nothing.
    """
    model = _one_line(payload.get("model")) or "未知模型"
    inputs = payload.get("inputs")
    inputs = inputs if isinstance(inputs, Mapping) else {}

    def _count(key: str) -> int:
        value = inputs.get(key)
        return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else 0

    parts = [f"模型 {model}"]
    quick_notes = _count("quick_notes")
    transcript_chars = _count("transcript_chars")
    participants = _count("participant_evidence")
    ocr_captures = _count("ocr_captures")
    parts.append(f"速记 {quick_notes} 条" if quick_notes else "无会中速记")
    if participants:
        parts.append(f"名册证据 {participants} 条")
    if ocr_captures:
        parts.append(f"截图 OCR {ocr_captures} 条")
    parts.append(f"转录 {transcript_chars} 字" if transcript_chars else "无转录")
    return " · ".join(parts)


def _render_summary(
    events: Sequence[Mapping[str, Any]],
    target: NoteTarget,
    links: entity_links.EntityIndex,
) -> str:
    """The approved AI summary, as a runtime-owned region like any other.

    This section exists because the summary used to be appended to the note by
    a second writer with its own idempotency marker. One file with two writers
    and two idempotency mechanisms is a file whose contents nobody can predict:
    the summary sat outside the three-way merge, so a user edit to it was not
    merged, not conflicted and not preserved -- it was overwritten the next
    time anything touched the note. Inside a marked region it gets the same
    protection every other section has.
    """
    payload = _summary_body(events)
    if payload is None:
        return ""
    body = _quote_markers(str(payload.get("markdown", "")).strip("\n"))
    if not body.strip():
        return ""
    # The summary is prose written about the meeting, so the same entity
    # mentions the context section links are worth linking here; `linkify`
    # already refuses to link anything that is not a confirmed vault entity.
    body = "\n".join(entity_links.linkify(line, links, target) for line in body.split("\n"))
    return "\n".join([
        "## AI 纪要",
        "",
        f"> [!abstract] {_summary_provenance(payload)}",
        "",
        body,
    ])


_SOURCE_LABELS = {
    "hotkey": "热键",
    "menu": "菜单",
    "dictation": "口述",
    "ocr": "截图识别",
    "import": "导入",
}


# An offset is mandatory, `Z` or `±HH:MM`. A bare local timestamp is refused
# rather than assumed to be UTC: the whole point of this field is which wall
# clock the user was looking at, and a value that does not say is not a weaker
# answer, it is a different question.
_ISO_CLOCK_RE = re.compile(
    r"^\d{4}-\d{2}-\d{2}[Tt]([01]\d|2[0-3]):([0-5]\d):[0-5]\d"
    r"(?:\.\d+)?(?:[Zz]|[+-](?:[01]\d|2[0-3]):[0-5]\d)$"
)


def _capture_clock(value: Any) -> str:
    """Wall-clock ``HH:MM`` for a capture, in the zone the client declared.

    Read out of the stored timestamp's own offset rather than converted to the
    reader's zone, because rendering must be a pure function of the events:
    converting locally would make the same cutoff render differently on a second
    machine and turn every cross-machine sync into a spurious diff.

    That puts a requirement on the client, and the contract states it:
    ``captured_at`` must carry the *local* UTC offset. A client that normalises
    to `Z` before sending has already destroyed the only record of which wall
    clock the user was looking at, and this function cannot recover it.

    Taken from the regex groups, not from a `value[11:16]` slice. The slice was
    right for one spelling and silently off-by-a-column for the others RFC3339
    allows -- a lowercase ``t``, or fractional seconds -- and a clock that is
    wrong only for some clients is worse than one that is wrong for all of them,
    because nobody reproduces it.

    Inbox captures are still not given a meeting timecode: there is no meeting
    start to be an offset from, so every line would read `00:00:00` -- a number
    that looks measured and is not.
    """
    if not isinstance(value, str):
        return ""
    match = _ISO_CLOCK_RE.fullmatch(value)
    if match is None:
        return ""
    return f"{match.group(1)}:{match.group(2)}"


def _render_inbox(
    events: Sequence[Mapping[str, Any]],
    target: NoteTarget,
    links: entity_links.EntityIndex,
    note_relative_path: str = "",
) -> str:
    """Captures that belong to no meeting, oldest first.

    The source is rendered on every line. A typed thought and a line lifted out
    of a screenshot by OCR are not equally trustworthy, and a note that lets
    the reader forget which one they are looking at cannot be audited later.
    """
    rows: list[tuple[str, Mapping[str, Any], int]] = []
    seen: set[str] = set()
    for arrival_index, event in enumerate(events):
        if event.get("event_type") != QUICK_NOTE_EVENT_TYPE:
            continue
        payload = event.get("payload")
        if not isinstance(payload, Mapping):
            continue
        note_id = payload.get("note_id")
        if not isinstance(note_id, str) or note_id in seen:
            continue
        seen.add(note_id)
        rows.append((note_id, payload, arrival_index))

    # Delivery order is not capture order: offline clients and durable outboxes
    # can submit an older thought after a newer one. Sorting by journal seq made
    # the rendered clock say 09:00 below 10:00, which is precisely when the
    # timestamp is meant to help. Invalid legacy timestamps retain stable
    # arrival order at the end rather than being guessed.
    def captured_key(row: tuple[str, Mapping[str, Any], int]) -> tuple[int, float, int]:
        value = row[1].get("captured_at")
        # Validation already pins this contract to RFC3339-with-offset. Avoid a
        # local try/except here: this module's write audit forbids recovery code
        # because a materializer error path may only re-raise, never perform a
        # compensating second write.
        if isinstance(value, str) and _ISO_CLOCK_RE.fullmatch(value):
            parsed = datetime.fromisoformat(
                value.replace("Z", "+00:00").replace("z", "+00:00"),
            )
            return (0, parsed.timestamp(), row[2])
        return (1, float(row[2]), row[2])

    rows.sort(key=captured_key)

    lines: list[str] = []
    for _note_id, payload, _arrival_index in rows:
        source = payload.get("source")
        text = (
            _untrusted_markdown_text(payload.get("text"))
            if source == "ocr"
            else _one_line(payload.get("text"))
        )
        if not text:
            continue
        if source != "ocr":
            text = entity_links.linkify(text, links, target)
        clock = _capture_clock(payload.get("captured_at"))
        label = _SOURCE_LABELS.get(source, _one_line(source) or "速记")
        prefix = f"- `{clock}` **{label}** " if clock else f"- **{label}** "
        if source == "ocr":
            embed = _screenshot_embed(payload, target, note_relative_path)
            if embed:
                text = f"{embed} {text}"
        tags = payload.get("tags")
        suffix = ""
        if isinstance(tags, Sequence) and not isinstance(tags, (str, bytes)):
            clean = [_one_line(tag) for tag in tags]
            clean = [tag for tag in clean if tag]
            if clean:
                suffix = "  " + " ".join(f"`{tag}`" for tag in clean)
        lines.append(prefix + text + suffix)
    if not lines:
        return ""
    return "\n".join(["## 速记", ""] + lines)


def _render_media(
    events: Sequence[Mapping[str, Any]],
    target: NoteTarget,
    note_relative_path: str,
) -> str:
    """Playable canonical audio links; connectors retain their legacy sidecars."""
    if target.id != "canonical-library":
        return ""
    rows: list[str] = []
    seen: set[str] = set()
    labels = {
        "mix": "混合录音",
        "mic": "麦克风",
        "system": "系统音频",
        "mobile": "移动端录音",
    }
    note_parent = PurePosixPath(note_relative_path).parent.as_posix()
    for event in events:
        if event.get("event_type") != PUBLISHED_AUDIO_EVENT_TYPE:
            continue
        payload = event.get("payload")
        assets = payload.get("assets") if isinstance(payload, Mapping) else None
        if not isinstance(assets, Sequence) or isinstance(assets, (str, bytes)):
            continue
        for asset in assets:
            if not isinstance(asset, Mapping):
                continue
            role, path = asset.get("role"), asset.get("path")
            if role not in labels or not isinstance(path, str) or path in seen:
                continue
            relative = posixpath.relpath(path, start=note_parent)
            rows.append(f"- [{labels[role]}]({relative})")
            seen.add(path)
    return "\n".join(["## 录音", "", *rows]) if rows else ""


def render_sections(
    events: Sequence[Mapping[str, Any]],
    target: NoteTarget,
    *,
    meeting_id: str,
    identities: Mapping[str, SpeakerIdentity] | None = None,
    people: PersonDirectory | None = None,
    links: entity_links.EntityIndex | None = None,
    kind: str = "meeting",
    note_relative_path: str = "",
) -> dict[str, str]:
    """The runtime-owned section bodies for one cutoff.

    Deterministic by construction: nothing derived from the current clock ever
    reaches the note, so re-rendering the same cutoff is byte-identical and a
    merge with no new events is a genuine no-op. ``identities`` is part of that
    input, not something looked up here -- rendering must stay a pure function
    of (events, target, identities, people, links) or "materialize twice" stops
    being a no-op the moment the user edits a person note.
    """
    identities = identities or {}
    people = people or PersonDirectory({})
    links = links or entity_links.EntityIndex()
    rendered = {
        "meta": _render_meta(meeting_id, kind=kind),
        "media": _render_media(events, target, note_relative_path),
        "participants": _render_participants(identities, events, target, people),
        "summary": _render_summary(events, target, links),
        "context": _render_context(
            events,
            target,
            people,
            links,
            note_relative_path,
        ),
        "actions": _render_actions(events, target, links),
        "captions": _render_captions(events, identities, target),
        "transcript": _render_transcript(events, identities, target),
        "inbox": _render_inbox(events, target, links, note_relative_path),
        # Compiled across meetings by `person_rollup` and written to a person
        # note, never to a meeting note, so there is nothing for a meeting
        # render to produce here. Present as an empty string rather than absent
        # because the comprehension below indexes every name in SECTION_ORDER.
        "appearances": "",
    }
    return {name: rendered[name] for name in SECTION_ORDER if rendered[name].strip()}


# --- parsing and merging ----------------------------------------------------

def parse_note(text: str, *, meeting_id: str) -> list[_Block]:
    """Split a note into user blocks and runtime-owned section blocks.

    Only regions carrying ``meeting=<meeting_id>`` belong to this meeting.
    Anything else -- including a region owned by a different meeting sharing
    the same document -- is user content and passes through verbatim.

    Malformed markers (nested, duplicated, unterminated, or an end without a
    begin) are refused rather than guessed at. Guessing would either duplicate
    a runtime section or swallow user text into one, and both are exactly the
    failure this module exists to prevent.
    """
    blocks: list[_Block] = []
    pending: list[str] = []
    current: str | None = None
    body: list[str] = []
    seen: set[str] = set()

    def flush_user() -> None:
        joined = "\n".join(pending).strip("\n")
        pending.clear()
        if joined.strip():
            blocks.append(_Block(kind="user", text=joined))

    # ``str.splitlines`` also breaks on \v, \f, \x1c-\x1e, \x85, U+2028 and
    # U+2029, all of which occur in prose pasted from other applications.
    # Splitting on them here would rewrite user text on every merge.
    for line in text.split("\n"):
        begin = _BEGIN_RE.match(line)
        end = _END_RE.match(line)
        if begin is not None and begin.group(2) != meeting_id:
            begin = None
        if end is not None and end.group(2) != meeting_id:
            end = None
        if begin:
            if current is not None:
                raise MaterializationNoteError(
                    f"nested runtime section marker inside section {current!r}"
                )
            name = begin.group(1)
            if name in seen:
                raise MaterializationNoteError(
                    f"duplicate runtime section marker: {name!r}"
                )
            seen.add(name)
            flush_user()
            current = name
            body = []
            continue
        if end:
            name = end.group(1)
            if current is None:
                raise MaterializationNoteError(
                    f"runtime section end without a begin: {name!r}"
                )
            if name != current:
                raise MaterializationNoteError(
                    f"runtime section {current!r} closed by {name!r}"
                )
            blocks.append(
                _Block(kind="section", name=current, text="\n".join(body).strip("\n"))
            )
            current = None
            body = []
            continue
        if current is None:
            pending.append(line)
        else:
            body.append(line)

    if current is not None:
        raise MaterializationNoteError(f"unterminated runtime section: {current!r}")
    flush_user()
    return blocks


def render_note(blocks: Iterable[_Block], *, meeting_id: str,
                owner: str = "meeting") -> str:
    parts: list[str] = []
    for block in blocks:
        if block.kind == "user":
            text = block.text.strip("\n")
            if text.strip():
                parts.append(text)
            continue
        body = block.text.strip("\n")
        parts.append(
            f"<!-- {MARKER_NAMESPACE}:begin section={block.name} "
            f"{owner}={meeting_id} -->\n"
            f"{body}\n"
            f"<!-- {MARKER_NAMESPACE}:end section={block.name} "
            f"{owner}={meeting_id} -->"
        )
    if not parts:
        return ""
    return "\n\n".join(parts) + "\n"


def _preserved_block(name: str, body: str, cutoff_seq: int) -> _Block:
    """The user's version of a runtime region, moved into user-owned space.

    Leaving it inside the runtime region would mean either losing it on the
    next cutoff or reporting the same conflict forever. Lifting it out makes
    the resolution stable: from here on it is ordinary user text that the
    runtime will never touch again.
    """
    quoted = _quote_markers(body.strip("\n"))
    return _Block(kind="user", text="\n".join([
        f"<!-- {MARKER_NAMESPACE}:preserved section={name} cutoff={cutoff_seq} -->",
        f"> [!warning] AIMeetings 保留了你对 `{name}` 区块的修改（cutoff {cutoff_seq}）",
        "> 运行时同时也改写了这一区块，因此没有替你猜测。你的版本原样保留在下面，",
        "> 请手动合并，然后删除本块。",
        "",
        quoted,
    ]))


def merge_note(
    existing: str,
    *,
    meeting_id: str,
    base_sections: Mapping[str, str],
    new_sections: Mapping[str, str],
    cutoff_seq: int,
    owner: str = "meeting",
) -> MergeResult:
    """Three-way merge of ``existing`` (ours) against ``new_sections`` (theirs).

    User blocks are copied through verbatim and in order. A runtime section
    converges to ``theirs`` only when it still matches ``base``; otherwise the
    on-disk version is preserved as user content first.
    """
    blocks = parse_note(existing, meeting_id=meeting_id)
    merged: list[_Block] = []
    conflicts: list[str] = []
    reinstated: list[str] = []
    handled: set[str] = set()

    for block in blocks:
        if block.kind == "user":
            merged.append(block)
            continue
        name = block.name
        handled.add(name)
        base = base_sections.get(name)
        theirs = new_sections.get(name)
        ours = block.text.strip("\n")
        if theirs is None:
            # The runtime no longer emits this section. Dropping it is only
            # safe when it is still exactly what we last wrote.
            if base is not None and ours == base.strip("\n"):
                continue
            conflicts.append(name)
            merged.append(_preserved_block(name, ours, cutoff_seq))
            continue
        theirs = theirs.strip("\n")
        if ours == theirs:
            merged.append(_Block(kind="section", name=name, text=theirs))
            continue
        if base is not None and ours == base.strip("\n"):
            merged.append(_Block(kind="section", name=name, text=theirs))
            continue
        conflicts.append(name)
        merged.append(_preserved_block(name, ours, cutoff_seq))
        merged.append(_Block(kind="section", name=name, text=theirs))

    for name in SECTION_ORDER:
        if name not in new_sections or name in handled:
            continue
        if name in base_sections:
            # The user deleted a region the runtime owns. No user-authored text
            # is lost by putting it back, and silently never publishing again
            # would be a worse failure than an unwanted heading.
            reinstated.append(name)
        merged = _splice(merged, _Block(kind="section", name=name,
                                        text=new_sections[name].strip("\n")))

    return MergeResult(text=render_note(merged, meeting_id=meeting_id, owner=owner),
                       conflicts=conflicts, reinstated=reinstated)


def _splice(blocks: list[_Block], block: _Block) -> list[_Block]:
    """Insert a section keeping ``SECTION_ORDER`` relative to existing ones."""
    index = _section_index(block.name)
    insert_at = None
    last_section = None
    for position, candidate in enumerate(blocks):
        if candidate.kind != "section":
            continue
        last_section = position
        if insert_at is None and _section_index(candidate.name) > index:
            insert_at = position
    if insert_at is None:
        insert_at = len(blocks) if last_section is None else last_section + 1
    return blocks[:insert_at] + [block] + blocks[insert_at:]


# --- durable materialization record ----------------------------------------

def _state_file(default: str, namespace: str) -> str:
    if not namespace:
        return default
    if not _MATERIALIZATION_NAMESPACE.fullmatch(namespace):
        raise MaterializationValidationError("invalid materialization namespace")
    stem, suffix = default.rsplit(".", 1)
    return f"{stem}.{namespace}.{suffix}"


def record_path(journal: MeetingJournal, *, namespace: str = "") -> Path:
    return confine(
        journal.state_workspace,
        journal.meeting_root / _state_file(MATERIALIZATION_FILE, namespace),
    )


def _lock_path(journal: MeetingJournal, *, namespace: str = "") -> Path:
    return confine(
        journal.state_workspace,
        journal.meeting_root / _state_file(MATERIALIZATION_LOCK_FILE, namespace),
    )


def load_record(
    journal: MeetingJournal, *, namespace: str = ""
) -> dict[str, Any] | None:
    """The last materialization for this meeting, or ``None`` if there is none.

    A malformed record is a hard failure, never an implicit "start over":
    treating an unreadable merge base as an empty one would let the next write
    overwrite user edits it can no longer recognise.
    """
    path = record_path(journal, namespace=namespace)
    if not path.exists():
        return None
    if not path.is_file():
        raise MaterializationStateError("materialization record is not a regular file")
    raw = _read_record_text(path)
    try:
        loaded = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise MaterializationStateError(
            "materialization record is not valid JSON"
        ) from exc
    return _validate_record(loaded, expected_meeting_id=journal.meeting_id)


def _read_record_text(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8")
    except UnicodeDecodeError as exc:
        raise MaterializationStateError(
            "materialization record is not valid UTF-8"
        ) from exc


def _validate_record(raw: Any, *, expected_meeting_id: str) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raise MaterializationStateError("materialization record must be an object")
    missing = _RECORD_KEYS - raw.keys()
    if missing:
        raise MaterializationStateError(
            f"materialization record missing fields: {sorted(missing)}"
        )
    extras = raw.keys() - _RECORD_KEYS
    if extras:
        raise MaterializationStateError(
            f"materialization record has unknown fields: {sorted(extras)}"
        )
    if raw["version"] != MATERIALIZATION_VERSION or isinstance(raw["version"], bool):
        raise MaterializationStateError("materialization record version must be 1")
    if raw["meeting_id"] != expected_meeting_id:
        raise MaterializationStateError("materialization record is for another meeting")
    cutoff = raw["cutoff_seq"]
    if isinstance(cutoff, bool) or not isinstance(cutoff, int) or cutoff < 0:
        raise MaterializationStateError("cutoff_seq must be a non-negative integer")
    revision = raw["commit_revision"]
    if isinstance(revision, bool) or not isinstance(revision, int) or revision < 1:
        raise MaterializationStateError("commit_revision must be a positive integer")
    for key in ("head_hash", "note_path", "note_sha256"):
        if not isinstance(raw[key], str):
            raise MaterializationStateError(f"{key} must be a string")
    sections = raw["sections"]
    if not isinstance(sections, dict) or not all(
        isinstance(key, str) and isinstance(value, str)
        for key, value in sections.items()
    ):
        raise MaterializationStateError("sections must map section names to text")
    return dict(raw)


def _save_record(
    journal: MeetingJournal, record: Mapping[str, Any], *, namespace: str = ""
) -> None:
    atomic_write_text(
        canonical_json_text(dict(record)) + "\n",
        record_path(journal, namespace=namespace),
    )


# --- driver -----------------------------------------------------------------

def _resolve_destination(
    target: NoteTarget,
    note_path: str | None,
    record: Mapping[str, Any] | None,
    *,
    meeting_id: str,
    events: Sequence[Mapping[str, Any]],
    relative_record_path: bool = False,
) -> Path:
    if target.is_file_target:
        return confine(target.root, target.location)
    candidate: Path
    if note_path is not None:
        text = note_path.strip()
        if not text:
            raise NoteTargetError("note path must not be empty")
        if not text.lower().endswith(".md"):
            raise NoteTargetError("a materialized note must be a .md document")
        candidate = target.root / text
    elif record is not None and record["note_path"]:
        candidate = (
            target.root / record["note_path"]
            if relative_record_path
            else Path(record["note_path"])
        )
    else:
        created = events[-1]["created_at"] if events else ""
        fields = {"date": str(created)[:10], "title": meeting_id}
        candidate = target.root / note_targets.render_name(target, fields)
    return confine(target.root, candidate)


def _read_note(destination: Path) -> str:
    """The note as text, or ``""`` when it does not exist yet.

    A note the runtime cannot decode is refused, never overwritten: it may be
    a user document written by another tool in another encoding, and replacing
    it with UTF-8 markdown would destroy it.
    """
    if not destination.is_file():
        return ""
    try:
        return destination.read_text(encoding="utf-8")
    except UnicodeDecodeError as exc:
        raise MaterializationNoteError(
            "the note on disk is not valid UTF-8 text"
        ) from exc


def _head_hash_at(events: Sequence[Mapping[str, Any]], cutoff_seq: int) -> str:
    if cutoff_seq <= 0:
        return ""
    return events[cutoff_seq - 1]["record_hash"]


def _existing_commit(
    journal: MeetingJournal, cutoff_seq: int, head_hash: str, state_key: str
) -> dict[str, Any] | None:
    return journal.find_materialization_commit(
        cutoff_seq, head_hash, state_key=state_key
    )


def _user_owned_note_text(text: str) -> str:
    """Text outside every runtime-owned marker region."""
    lines: list[str] = []
    inside_runtime = False
    for line in text.splitlines():
        stripped = line.strip()
        if is_section_begin(stripped):
            inside_runtime = True
            continue
        if is_section_end(stripped):
            inside_runtime = False
            continue
        if not inside_runtime:
            lines.append(line)
    return "\n".join(lines)


def _link_index(
    events: Sequence[Mapping[str, Any]],
    identities: Mapping[str, SpeakerIdentity],
    people: PersonDirectory,
    target: NoteTarget,
    topics_dir: str,
    existing_note: str = "",
) -> entity_links.EntityIndex:
    """Which names have earned a backlink from this meeting's prose.

    A person qualifies only by the same test the participant list uses: a human
    confirmed the identity and the vault holds a note under that name. Roster
    confirmations count too, because「确认为参会人」*is* that human judgement --
    it is the only way somebody who never spoke can be linked at all.

    Deliberately scoped to this meeting rather than to the whole vault. A
    global index would link every colleague whose name happens to appear in a
    sentence, and a backlink is only visible from the other side, so the user
    would never see the mistake from the note they are reading.
    """
    names = [
        identity.name for identity in identities.values() if identity.linkable
    ]
    for _offset, _seq, kind, body, _range in _context_rows(events):
        if kind != "participant_change":
            continue
        action = _one_line(body.get("action"))
        if not _confirmed_flag(body.get("confirmed_by_human")):
            continue
        resolved = people.name_for(body.get("person_id"))
        if resolved:
            names.append(resolved)
    return entity_links.EntityIndex.build(
        people=names,
        topics=[
            *entity_links.existing_link_targets(
                target.root,
                _user_owned_note_text(existing_note),
            ),
            *entity_links.topic_names(target.root, topics_dir),
        ],
    )


def materialize(
    journal: MeetingJournal,
    *,
    cutoff_seq: int,
    target: NoteTarget,
    note_path: str | None = None,
    writer: Callable[[str, Path], None] | None = None,
    people: PersonDirectory | None = None,
    people_dir: str = "",
    topics_dir: str = "",
    kind: str = "meeting",
    state_namespace: str = "",
    relative_record_path: bool = False,
) -> dict[str, Any]:
    """Publish one committed cutoff into the Vault note for this meeting.

    Ordering is enforced against the durable record: replaying an older cutoff
    is refused, and a cutoff whose history no longer matches what we last
    materialized is refused as a fork. Both are honest failures rather than a
    write that would silently rewrite the note from a history the user never
    saw.

    ``people`` resolves the meeting's speaker tags to person notes so they can
    be rendered as ``[[wikilinks]]``. It defaults to a scan of the target's own
    root, which is where person profiles live; pass one explicitly to reuse a
    cached directory or -- in a test -- to keep the scan hermetic. A directory
    that cannot be read is empty rather than fatal: an unresolvable speaker
    renders as its bare tag, which is exactly the behaviour before person
    linking existed.

    ``topics_dir`` is the vault-relative folder of project/document notes whose
    names may be linked from note prose. It is empty by default, so a vault
    only ever gains topic backlinks after the user names the folder holding the
    notes those links would point at.
    """
    if isinstance(cutoff_seq, bool) or not isinstance(cutoff_seq, int) or cutoff_seq < 0:
        raise MaterializationValidationError("cutoff_seq must be a non-negative integer")

    lock_path = _lock_path(journal, namespace=state_namespace)
    with _lock_for(lock_path), _process_lock(lock_path):
        report = journal.recover()
        events = report.events
        current_seq = events[-1]["seq"] if events else 0
        if cutoff_seq > current_seq:
            raise MaterializationValidationError(
                f"cutoff_seq={cutoff_seq} exceeds current_seq={current_seq}"
            )

        record = load_record(journal, namespace=state_namespace)
        head_hash = _head_hash_at(events, cutoff_seq)
        if record is not None:
            if cutoff_seq < record["cutoff_seq"]:
                raise MaterializationOrderError(
                    f"cutoff_seq={cutoff_seq} is older than the materialized "
                    f"cutoff_seq={record['cutoff_seq']}"
                )
            if _head_hash_at(events, record["cutoff_seq"]) != record["head_hash"]:
                raise MaterializationForkError(
                    "the journal no longer contains the materialized history"
                )

        destination = _resolve_destination(
            target,
            note_path,
            record,
            meeting_id=journal.meeting_id,
            events=events,
            relative_record_path=relative_record_path,
        )
        selected = [event for event in events if event["seq"] <= cutoff_seq]
        directory = (
            people if people is not None
            else PersonDirectory.from_vault(target.root, people_dir=people_dir)
        )
        identities = person_identity.resolve_identities(selected, directory)
        existing = _read_note(destination)
        note_relative_path = destination.relative_to(target.root).as_posix()
        new_sections = render_sections(
            selected, target, meeting_id=journal.meeting_id,
            identities=identities,
            people=directory,
            links=_link_index(
                selected, identities, directory, target, topics_dir,
                existing_note=existing,
            ),
            kind=kind,
            note_relative_path=note_relative_path,
        )
        base_sections = dict(record["sections"]) if record is not None else {}
        merged = merge_note(
            existing,
            meeting_id=journal.meeting_id,
            base_sections=base_sections,
            new_sections=new_sections,
            cutoff_seq=cutoff_seq,
        )

        unchanged = (
            record is not None
            and record["cutoff_seq"] == cutoff_seq
            and record["head_hash"] == head_hash
            and (
                target.root / record["note_path"]
                if relative_record_path
                else Path(record["note_path"])
            ) == destination
            and merged.text == existing
        )
        if unchanged:
            return {
                "status": "unchanged",
                "meeting_id": journal.meeting_id,
                "cutoff_seq": cutoff_seq,
                "commit_revision": record["commit_revision"],
                "head_hash": head_hash,
                "note_path": str(destination),
                "note_name": destination.name,
                "sections": list(new_sections),
                "conflicts": [],
                "reinstated": [],
                "backup": "",
                "digest": record["note_sha256"],
            }

        state_key = (
            f"materialization_{state_namespace}"
            if state_namespace
            else "materialization"
        )
        manifest = _existing_commit(journal, cutoff_seq, head_hash, state_key)
        if manifest is None:
            base_state = {
                state_key: {
                    "version": MATERIALIZATION_VERSION,
                    "cutoff_seq": record["cutoff_seq"] if record else 0,
                    "head_hash": record["head_hash"] if record else "",
                    "note_sha256": record["note_sha256"] if record else "",
                    # The absolute note path is deliberately absent: a commit
                    # payload is a durable artifact and must not embed a
                    # location under the user's home directory.
                    "sections": base_sections,
                }
            }
            try:
                staged = journal.stage_cutoff(cutoff_seq, base_state=base_state)
            except JournalValidationError as exc:
                raise MaterializationValidationError(str(exc)) from exc
            manifest = journal.commit_staging(staged["staging_id"])

        saved = backup(destination, target)
        write = writer or atomic_write_text
        write(merged.text, destination)

        stored_note_path = (
            destination.relative_to(target.root).as_posix()
            if relative_record_path
            else str(destination)
        )
        _save_record(journal, {
            "version": MATERIALIZATION_VERSION,
            "meeting_id": journal.meeting_id,
            "cutoff_seq": cutoff_seq,
            "commit_revision": manifest["commit_revision"],
            "head_hash": head_hash,
            "note_path": stored_note_path,
            "note_sha256": note_digest(destination),
            "sections": dict(new_sections),
        }, namespace=state_namespace)
        return {
            "status": "written",
            "meeting_id": journal.meeting_id,
            "cutoff_seq": cutoff_seq,
            "commit_revision": manifest["commit_revision"],
            "head_hash": head_hash,
            "note_path": str(destination),
            "note_name": destination.name,
            "sections": list(new_sections),
            "conflicts": merged.conflicts,
            "reinstated": merged.reinstated,
            "backup": str(saved) if saved else "",
            "digest": note_digest(destination),
        }


class _process_lock:
    """Cross-process exclusion for materialization.

    Deliberately a *different* lock file from the journal's own: the journal's
    lock is not reentrant, and materialization has to call several journal
    operations in sequence.
    """

    def __init__(self, path: Path):
        self._lock = SingleInstanceLock(
            path, error_message="meeting note is being materialized by another process"
        )

    def __enter__(self) -> "_process_lock":
        try:
            self._lock.__enter__()
        except RuntimeError as exc:
            raise MaterializationLockedError(str(exc)) from exc
        return self

    def __exit__(self, *args: object) -> None:
        self._lock.__exit__(*args)


__all__ = [
    "MATERIALIZATION_FILE",
    "MATERIALIZATION_VERSION",
    "SECTION_ORDER",
    "MaterializationError",
    "MaterializationForkError",
    "MaterializationLockedError",
    "MaterializationNoteError",
    "MaterializationOrderError",
    "MaterializationStateError",
    "MaterializationValidationError",
    "MergeResult",
    "load_record",
    "materialize",
    "merge_note",
    "parse_note",
    "record_path",
    "render_note",
    "render_sections",
]
