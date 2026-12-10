"""Find what was actually said, across one meeting or across all of them.

The library could already filter meetings by title and grep published
transcript *files* for a substring. Neither answers the question a user
actually has mid-meeting — "what did we decide about the vendor last month?" —
because a substring match has no ranking, cannot span more than one meeting's
finished note, and carries no media offset, so nothing it returns can be played
back or cited.

This searches the meeting journal instead, which is where captions, quick
notes, decisions and (since transcripts are ingested into it) the authoritative
transcript all live together, each already anchored to a millisecond offset in
the recording. Every excerpt this returns can therefore be pointed at: meeting,
event, offset.

Ranking is deliberately plain lexical scoring with no index and no model. It
runs on a laptop against a local vault with no network and no background
process to keep warm, and it must return something useful the first time it is
ever called — a semantic index would have to be built before it could answer at
all, and would be stale for the meeting currently being recorded, which is the
one the user is asking about.
"""

from __future__ import annotations

import math
import re
import unicodedata
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable, Iterator, Mapping, Sequence

from .meeting_journal import JOURNAL_FOLDER, JournalError, MeetingJournal
from .vault_materializer import (
    CAPTION_EVENT_TYPE,
    CONTEXT_EVENT_TYPE,
    PUBLISHED_TRANSCRIPT_EVENT_TYPE,
    TRANSCRIPT_EVENT_TYPE,
)

# What each source is worth when the same words could be found in more than
# one. A quick note is something the user chose to write down, so it outranks a
# line they merely happened to say.
_SOURCE_WEIGHTS = {
    CONTEXT_EVENT_TYPE: 1.35,
    TRANSCRIPT_EVENT_TYPE: 1.0,
    PUBLISHED_TRANSCRIPT_EVENT_TYPE: 1.0,
    CAPTION_EVENT_TYPE: 0.85,
}

_SEARCHABLE_TYPES = tuple(_SOURCE_WEIGHTS)

MAX_QUERY_LENGTH = 200
MAX_EXCERPT_CHARS = 400
DEFAULT_LIMIT = 12

_WORD_RE = re.compile(r"[0-9a-z]+", re.ASCII)


def _is_cjk(char: str) -> bool:
    """Whether ``char`` belongs to a script written without spaces.

    Chinese is the primary language of these meetings and has no word
    delimiters, so splitting on whitespace would make the entire sentence one
    token and only exact-sentence queries would ever match.
    """
    return unicodedata.category(char) == "Lo"


def tokenize(text: str) -> list[str]:
    """Terms for matching: ASCII words, plus character bigrams for CJK runs.

    Bigrams rather than single characters because a single Chinese character is
    roughly as selective as a single English letter — "会" matches almost every
    meeting ever recorded — while a two-character window is close enough to a
    word to rank usefully without a segmentation dictionary this runtime would
    then have to ship, version and keep current.

    A one-character run still yields that character, so a query that is a
    single ideograph is not silently reduced to no query at all.
    """
    lowered = text.casefold()
    tokens: list[str] = []
    run: list[str] = []

    def flush_run() -> None:
        if not run:
            return
        if len(run) == 1:
            tokens.append(run[0])
        else:
            tokens.extend(
                run[index] + run[index + 1] for index in range(len(run) - 1)
            )
        run.clear()

    for char in lowered:
        if _is_cjk(char):
            run.append(char)
            continue
        flush_run()
    flush_run()

    tokens.extend(_WORD_RE.findall(lowered))
    return tokens


@dataclass(frozen=True)
class Excerpt:
    """One citable passage: what was said, where, and how to hear it again."""

    meeting_id: str
    event_id: str
    seq: int
    source: str
    media_offset_ms: int
    text: str
    speaker: str | None = None
    kind: str | None = None
    score: float = 0.0
    # Set only for passages that came from a note the user wrote rather than
    # from a journal. A vault passage has no recording behind it, so it must not
    # be handed back with a meeting id and a `00:00:00` offset — a caller would
    # render a play button that plays nothing and a citation pointing at a
    # meeting where the sentence was never said.
    note_path: str | None = None
    note_line: int | None = None
    note_target_id: str | None = None

    @property
    def is_vault(self) -> bool:
        return self.note_path is not None

    def as_public(self) -> dict[str, Any]:
        """The wire shape. Field names match the control API's camelCase."""
        if self.is_vault:
            payload: dict[str, Any] = {
                "source": self.source,
                "targetId": self.note_target_id,
                "notePath": self.note_path,
                "text": self.text,
                "score": round(self.score, 4),
            }
            if self.note_line is not None:
                payload["line"] = self.note_line
            if self.kind:
                payload["kind"] = self.kind
            return payload
        payload = {
            "meetingId": self.meeting_id,
            "eventId": self.event_id,
            "seq": self.seq,
            "source": self.source,
            "mediaOffsetMs": self.media_offset_ms,
            "text": self.text,
            "score": round(self.score, 4),
        }
        if self.speaker:
            payload["speaker"] = self.speaker
        if self.kind:
            payload["kind"] = self.kind
        return payload


@dataclass
class _Candidate:
    excerpt: Excerpt
    tokens: Counter


def meeting_ids(state_dir: Path | str) -> list[str]:
    """Every meeting with a journal on this machine, newest-looking last.

    Ordering is by directory name only, which is a UUID and therefore
    arbitrary; callers that care about time sort by the excerpts they get back.
    Returns ``[]`` rather than raising when the workspace has never held a
    meeting, which is the state of a fresh install.
    """
    root = Path(state_dir) / JOURNAL_FOLDER
    try:
        entries = sorted(item.name for item in root.iterdir() if item.is_dir())
    except OSError:
        return []
    return entries


def _offset(payload: Mapping[str, Any]) -> int:
    for key in ("media_offset_ms", "start_ms"):
        value = payload.get(key)
        if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
            return value
    return 0


def _body(payload: Mapping[str, Any]) -> Mapping[str, Any]:
    """The members that carry the event's own content.

    `meeting_context` wraps its kind-specific members in a nested `payload`
    (the envelope holds `kind` and `media_offset_ms`; the body holds the text
    the user typed), while captions and transcript segments carry their text
    directly. Reading only the outer level made every quick note, decision and
    action item invisible to search — the notes the user deliberately captured
    were the one thing that could not be found.
    """
    nested = payload.get("payload")
    return nested if isinstance(nested, Mapping) else payload


def _text(payload: Mapping[str, Any]) -> str:
    body = _body(payload)
    value = body.get("text")
    if not isinstance(value, str):
        return ""
    collapsed = " ".join(value.split())
    return collapsed[:MAX_EXCERPT_CHARS]


def _speaker(payload: Mapping[str, Any]) -> str | None:
    body = _body(payload)
    for source in (payload, body):
        for key in ("speaker_label", "speaker_tag", "speaker"):
            value = source.get(key)
            if isinstance(value, str) and value.strip():
                return value.strip()
    return None


def _candidates_for_meeting(
    state_dir: Path | str, meeting: str
) -> Iterator[_Candidate]:
    """Text-bearing events of one meeting, as scorable candidates.

    A journal that is corrupt, quarantined, locked by a live writer or simply
    gone yields nothing instead of raising: search runs *during* a meeting, and
    one unreadable meeting must not be able to make the whole library
    unsearchable.
    """
    try:
        journal = MeetingJournal(state_dir, meeting)
        if not journal.meeting_root.is_dir():
            return
        events = journal.validate().events
    except (JournalError, OSError, ValueError):
        return

    # Captions are the live approximation of the same sentences the final
    # transcript states authoritatively. Once the transcript has landed,
    # keeping both would return every line twice and let the rougher wording
    # outrank the accurate one.
    has_transcript = any(
        event.get("event_type") in {
            TRANSCRIPT_EVENT_TYPE, PUBLISHED_TRANSCRIPT_EVENT_TYPE,
        }
        for event in events
    )

    for event in events:
        source = event.get("event_type")
        if source not in _SEARCHABLE_TYPES:
            continue
        if source == CAPTION_EVENT_TYPE and has_transcript:
            continue
        payload = event.get("payload")
        if not isinstance(payload, Mapping):
            continue
        text = _text(payload)
        if not text:
            continue
        tokens = Counter(tokenize(text))
        if not tokens:
            continue
        yield _Candidate(
            excerpt=Excerpt(
                meeting_id=meeting,
                event_id=str(event.get("event_id", "")),
                seq=int(event.get("seq", 0)),
                source=str(source),
                media_offset_ms=_offset(payload),
                text=text,
                speaker=_speaker(payload),
                kind=payload.get("kind") if isinstance(payload.get("kind"), str) else None,
            ),
            tokens=tokens,
        )


def search(
    state_dir: Path | str,
    query: str,
    *,
    meeting_ids_filter: Sequence[str] | None = None,
    limit: int = DEFAULT_LIMIT,
) -> list[Excerpt]:
    """Rank passages matching ``query`` across the requested meetings.

    ``meeting_ids_filter`` scopes the search; ``None`` searches every meeting on
    the machine, which is what makes "did we already decide this?" answerable.

    Scoring is tf-idf over the candidates actually considered, so a term that
    appears in almost every meeting contributes almost nothing and the rare term
    in the query is what decides the ranking. Rarity is measured against the
    candidate set rather than a stored corpus, so the ranking of a search
    scoped to one meeting is about that meeting.
    """
    needle = (query or "").strip()
    if not needle:
        return []
    query_tokens = set(tokenize(needle[:MAX_QUERY_LENGTH]))
    if not query_tokens:
        return []

    wanted = list(meeting_ids_filter) if meeting_ids_filter is not None else meeting_ids(state_dir)
    candidates: list[_Candidate] = []
    for meeting in wanted:
        for candidate in _candidates_for_meeting(state_dir, meeting):
            if query_tokens & candidate.tokens.keys():
                candidates.append(candidate)
    if not candidates:
        return []

    document_frequency = Counter()
    for candidate in candidates:
        document_frequency.update(query_tokens & candidate.tokens.keys())
    total = len(candidates)

    scored: list[Excerpt] = []
    for candidate in candidates:
        matched = query_tokens & candidate.tokens.keys()
        length = max(sum(candidate.tokens.values()), 1)
        raw = 0.0
        for token in matched:
            # +1 inside the log keeps a token present in every candidate at a
            # positive-but-tiny weight instead of exactly zero, so a query made
            # entirely of common terms still ranks by term frequency rather
            # than collapsing to an arbitrary order.
            idf = math.log(1 + total / document_frequency[token])
            raw += idf * candidate.tokens[token] / length
        coverage = len(matched) / len(query_tokens)
        score = raw * coverage * _SOURCE_WEIGHTS.get(candidate.excerpt.source, 1.0)
        if score <= 0:
            continue
        scored.append(
            Excerpt(
                meeting_id=candidate.excerpt.meeting_id,
                event_id=candidate.excerpt.event_id,
                seq=candidate.excerpt.seq,
                source=candidate.excerpt.source,
                media_offset_ms=candidate.excerpt.media_offset_ms,
                text=candidate.excerpt.text,
                speaker=candidate.excerpt.speaker,
                kind=candidate.excerpt.kind,
                score=score,
            )
        )

    # Ties broken by position, not by dict order, so repeating a search returns
    # the same list — a citation the user followed yesterday still resolves.
    scored.sort(key=lambda item: (-item.score, item.meeting_id, item.seq))
    return scored[: max(1, limit)]
