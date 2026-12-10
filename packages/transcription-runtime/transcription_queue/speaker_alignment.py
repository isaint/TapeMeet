"""Speaker identity across the seams of a very long recording.

A recording longer than the provider accepts is cut into windows, and every
window is diarized on its own: "Speaker 1" in window 2 is not, in general,
"Speaker 1" in window 1. The macOS app (``PostTranscript.longChunks`` /
``link`` / ``assembleNumbered``, 2.56) solves this with overlap: windows of up
to 80 minutes that share 180 seconds with their neighbour. In the shared
stretch the same voices are heard twice, so for every speaker of the later
window we add up how many seconds they coincide with each speaker already
known from the earlier window, and give the pair with the most shared time the
same identity — one-to-one, at least one second, otherwise a new identity.

The later window's copy of the shared stretch is then dropped (the earlier
window already has it), and the result is re-expressed as one Fast
Transcription-shaped ``{"phrases": [...]}`` with offsets on the whole
recording's clock. Everything downstream — note body, timed sidecar, SRT,
local summary — reads it exactly like a response for the whole file.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any, Iterable, Sequence

from .timed_transcript import _span, numbered_transcript_segments

LONG_CHUNK_SECONDS = 4800.0
LONG_OVERLAP_SECONDS = 180.0
#: Two windows are neighbours when the later one starts where the earlier one
#: ends minus the overlap, give or take container rounding.
CONTIGUOUS_TOLERANCE_SECONDS = 2.0
MIN_SHARED_SECONDS = 1.0
MIN_PIECE_SECONDS = 0.1


@dataclass
class Piece:
    offset: float | None          # seconds from the window start; None when untimed
    duration: float
    speaker: int | None           # the window's own 1-based number
    text: str


@dataclass
class Part:
    start: float                  # seconds on the recording's clock
    duration: float
    pieces: list[Piece] = field(default_factory=list)


def window_plan(total: float, seconds: float = LONG_CHUNK_SECONDS,
                overlap: float = LONG_OVERLAP_SECONDS) -> list[tuple[float, float]]:
    """``[(start, length)]`` of equal windows, neighbours sharing ``overlap``.

    Same arithmetic as ``longChunks``: ``n`` windows of at most ``seconds``
    each, so a recording slightly over the limit becomes two near-equal halves
    instead of a full window and a sliver.
    """
    if total <= 0:
        return []
    if total <= seconds:
        return [(0.0, total)]
    if overlap >= seconds:
        raise ValueError("overlap must be shorter than a window")
    count = math.ceil((total - overlap) / (seconds - overlap))
    step = (total - overlap) / count
    return [(index * step, min(step + overlap, total - index * step)) for index in range(count)]


def pieces(response: Any) -> list[Piece]:
    """The response's phrases with their timing, in order."""
    out: list[Piece] = []
    for raw, text, number in numbered_transcript_segments(response):
        if not text:
            continue
        span = _span(raw)
        if span is None:
            out.append(Piece(None, 0.0, number, text))
        else:
            out.append(Piece(span[0] / 1000.0, max(0.0, (span[1] - span[0]) / 1000.0), number, text))
    return out


def contiguous(earlier: Part, later: Part, overlap: float) -> bool:
    return (
        overlap > 0
        and later.start > earlier.start
        and abs(earlier.start + earlier.duration - (later.start + overlap)) < CONTIGUOUS_TOLERANCE_SECONDS
    )


def link_next(previous: Part | None, previous_map: dict[int, int], part: Part,
              overlap: float, next_identity: int) -> tuple[dict[int, int], int]:
    """``part``'s speakers mapped onto ``previous``'s identities.

    ``overlap`` is how many seconds at the start of ``part`` the previous window
    also covers (0 when they do not touch). Speakers that match nobody get
    fresh identities counted from ``next_identity``; returns the mapping and
    the updated counter. Also used by the live board, window by window.
    """
    mapping: dict[int, int] = {}
    if previous is not None and overlap > 0:
        votes: dict[tuple[int, int], float] = {}
        for piece in part.pieces:
            if piece.speaker is None or piece.offset is None or piece.offset >= overlap:
                continue
            a0 = part.start + piece.offset
            a1 = min(a0 + max(piece.duration, MIN_PIECE_SECONDS), part.start + overlap)
            for other in previous.pieces:
                if other.speaker is None or other.offset is None:
                    continue
                identity = previous_map.get(other.speaker)
                if identity is None:
                    continue
                b0 = previous.start + other.offset
                b1 = b0 + max(other.duration, MIN_PIECE_SECONDS)
                shared = min(a1, b1) - max(a0, b0)
                if shared > 0:
                    votes[(piece.speaker, identity)] = votes.get((piece.speaker, identity), 0.0) + shared
        taken: set[int] = set()
        for (local, identity), shared in sorted(votes.items(), key=lambda item: (-item[1], item[0])):
            if local in mapping or identity in taken or shared < MIN_SHARED_SECONDS:
                continue
            mapping[local] = identity
            taken.add(identity)
    for piece in part.pieces:
        if piece.speaker is not None and piece.speaker not in mapping:
            next_identity += 1
            mapping[piece.speaker] = next_identity
    return mapping, next_identity


def link(parts: Sequence[Part], overlap: float = LONG_OVERLAP_SECONDS) -> list[dict[int, int]]:
    """Per window, ``{window speaker number: recording-wide identity}``."""
    maps: list[dict[int, int]] = []
    next_identity = 1000
    for index, part in enumerate(parts):
        touching = index > 0 and contiguous(parts[index - 1], part, overlap)
        mapping, next_identity = link_next(
            parts[index - 1] if touching else None, maps[index - 1] if touching else {},
            part, overlap if touching else 0.0, next_identity)
        maps.append(mapping)
    return maps


def merge(parts: Sequence[Part], overlap: float = LONG_OVERLAP_SECONDS) -> dict[str, Any]:
    """One ``{"phrases": [...]}`` for the whole recording.

    In each window that continues the previous one, phrases starting inside
    the shared stretch are dropped: the earlier window already carries them.
    Speakers are renumbered 1..N in order of first appearance, the order the
    note body numbers them in anyway.
    """
    maps = link(parts, overlap)
    rows: list[tuple[float, int, dict[str, Any]]] = []
    order = 0
    for index, part in enumerate(parts):
        cut = (part.start + overlap
               if index > 0 and contiguous(parts[index - 1], part, overlap) else -math.inf)
        for piece in part.pieces:
            if piece.offset is not None:
                at = part.start + piece.offset
                if at < cut:
                    continue
            else:
                # An untimed phrase cannot be placed inside or outside the
                # shared stretch; keep it at its window's start.
                at = part.start if cut == -math.inf else cut
            phrase: dict[str, Any] = {"text": piece.text}
            if piece.speaker is not None:
                phrase["speaker"] = maps[index][piece.speaker]
            if piece.offset is not None:
                phrase["offsetMilliseconds"] = int(round(at * 1000))
                phrase["durationMilliseconds"] = int(round(piece.duration * 1000))
            rows.append((at, order, phrase))
            order += 1
    rows.sort(key=lambda row: (row[0], row[1]))
    names: dict[int, int] = {}
    phrases = []
    for _, _, phrase in rows:
        if "speaker" in phrase:
            phrase["speaker"] = names.setdefault(phrase["speaker"], len(names) + 1)
        phrases.append(phrase)
    return {"phrases": phrases, "aimeetings_merge": {
        "windows": len(parts), "overlap_seconds": overlap,
        "speakers": len(names),
    }}


def text_part(start: float, duration: float, text: str) -> Part:
    """A window that only produced rendered text (``**Speaker N:** …`` lines).

    Used when a window had to fall back to the halving path: its speakers
    cannot be linked, so each gets an identity of its own, and its lines are
    untimed.
    """
    import re

    pattern = re.compile(r"^\*\*Speaker (?P<id>[^:*\n]+?):\*\*\s*(?P<text>.*)$")
    labels: dict[str, int] = {}
    result = Part(start, duration)
    for line in (part.strip() for part in text.split("\n\n")):
        if not line:
            continue
        match = pattern.match(line)
        if match:
            number = labels.setdefault(match.group("id").strip(), len(labels) + 1)
            result.pieces.append(Piece(None, 0.0, number, match.group("text").strip()))
        else:
            result.pieces.append(Piece(None, 0.0, None, line))
    return result


def parts_from_responses(windows: Iterable[tuple[float, float, Any]]) -> list[Part]:
    return [Part(start, duration, pieces(response)) for start, duration, response in windows]
