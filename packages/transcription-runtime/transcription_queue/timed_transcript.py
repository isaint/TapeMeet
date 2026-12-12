"""Per-segment timing for the authoritative transcript.

``transcript_text`` renders the note body and discards every offset the
provider reported, so nothing downstream can jump from a line of transcript to
the moment it was said. This module keeps that timing as a sidecar of
``final-transcript-segment-v1`` objects (see
``packages/contracts/schemas/final-transcript-segment-v1.schema.json``).

Three properties matter more than the extraction itself:

- **The note body is untouched.** This is additive. The sidecar is written
  beside the transcript; the transcript's bytes do not change.
- **Only the fast path may be emitted.** ``source`` is a const pinned to
  ``azure_speech_fast_transcription``. Emitting for any other provider would
  launder that provider's output into an authoritative segment, which is the
  single failure mode the v1 contracts exist to prevent.
- **No timing means no sidecar.** An empty or all-zero sidecar looks like real
  data to a reader and is worse than its absence.
"""

from __future__ import annotations

import hashlib
import json
import uuid
from typing import Any, Mapping, Sequence

# `AzureSpeechProvider.name`. It is the only provider that calls
# `/speechtotext/transcriptions:transcribe`, the fast transcription endpoint
# the `source` const names.
FAST_TRANSCRIPTION_PROVIDER = "azure_speech"
FAST_TRANSCRIPTION_SOURCE = "azure_speech_fast_transcription"
FAST_TRANSCRIPTION_PROVIDER_ID = "azure_speech"

# Azure reports offsets under one of two spellings depending on the API: the
# fast transcription response uses milliseconds, the older batch response uses
# 100-nanosecond ticks. Copying a tick count into `start_ms` would place a 1.2s
# phrase 12,000 seconds into the media, so the unit has to travel with the key.
_TIMING_KEYS: tuple[tuple[str, str, int], ...] = (
    ("offsetMilliseconds", "durationMilliseconds", 1),
    ("offsetInTicks", "durationInTicks", 10_000),
)


def _segment_speaker(segment: dict[str, Any]) -> str | None:
    """The first speaker-ish field the segment actually carries.

    Chained ``or`` would discard a legitimate ``0`` — channel indices and some
    diarizers are zero-based — and emit that line with no speaker at all."""
    for key in ("speaker", "speaker_id", "channel"):
        value = segment.get(key)
        if value is not None and value != "":
            return str(value)
    return None


def numbered_transcript_segments(value: Any) -> list[tuple[dict[str, Any], str, int | None]]:
    """The provider's segments, in note order, as ``(segment, text, number)``.

    Extracted so a second reader (the timed-segment sidecar) can walk exactly
    the same segments the note body was rendered from. Two independent walks
    would drift — a different speaker number or a different ``nBest`` pick would
    make the sidecar describe a transcript nobody is reading.

    Providers label speakers however they like — "A", 0, "SPEAKER_1". The rest
    of the product (the naming sheet, the protocol prompt, the local pipeline)
    speaks in "Speaker 1", "Speaker 2", so normalise here rather than leaking
    one provider's alphabet into every note and settings screen.
    """
    picked: list[tuple[dict[str, Any], str, int | None]] = []
    speaker_numbers: dict[str, int] = {}
    if not isinstance(value, dict):
        return picked
    segments = value.get("segments")
    if not isinstance(segments, list):
        phrases = value.get("phrases")
        if isinstance(phrases, list) and any(
            isinstance(item, dict) and item.get("speaker") is not None for item in phrases
        ):
            segments = phrases
        else:
            segments = value.get("combinedPhrases") or phrases
    if not isinstance(segments, list):
        return picked
    for segment in segments:
        if not isinstance(segment, dict):
            continue
        text = segment.get("text") or segment.get("display") or segment.get("lexical")
        if not text and isinstance(segment.get("nBest"), list) and segment["nBest"]:
            best = segment["nBest"][0]
            if isinstance(best, dict):
                text = best.get("display") or best.get("lexical")
        if not text:
            continue
        speaker = _segment_speaker(segment)
        number = None
        if speaker is not None:
            number = speaker_numbers.setdefault(speaker, len(speaker_numbers) + 1)
        picked.append((segment, str(text).strip(), number))
    return picked


def stable_uuid4(digest: bytes) -> str:
    """A deterministic identifier that satisfies the narrowest contract in play.

    ``uuid.uuid5`` is the obvious way to derive a stable UUID from a string.
    The transcription contracts now admit v5 and would accept one; the
    meeting-journal contracts do not, and a ``meeting_id`` minted here reaches
    them. So the digest is reshaped into v4 form: same determinism, the shape
    every contract that names this field accepts. Reruns of a job therefore
    republish byte-identical identifiers instead of inventing new ones.

    The cost is honest and worth naming: a hash-derived id becomes
    indistinguishable from a random one, so nothing downstream can read
    provenance off the version nibble. That is a deliberate trade against the
    journal rejecting the record outright, and it ends the day the journal
    contracts widen -- which ``SharedIdentifierTests`` will announce.
    """
    raw = bytearray(digest[:16])
    raw[6] = (raw[6] & 0x0F) | 0x40
    raw[8] = (raw[8] & 0x3F) | 0x80
    return str(uuid.UUID(bytes=bytes(raw)))


def stable_meeting_id(source_hash: str) -> str:
    """The meeting identity for a queue job.

    The queue has no UUID for a job — it is keyed by the sha256 of its audio —
    but the contract requires one, so derive it from the hash that already
    identifies the recording.
    """
    return stable_uuid4(hashlib.sha256(f"aimeetings/meeting/{source_hash}".encode("utf-8")).digest())


def _stable_segment_id(meeting_id: str, index: int, start_ms: int, text: str) -> str:
    """A deterministic id for one segment, shaped as a v4 UUID on purpose.

    Unlike ``meeting_id``, ``segment_id`` reaches no journal schema, so the
    reshape here is *not* compelled the way it is in :func:`stable_meeting_id`.
    A real ``uuid.uuid5`` would advertise the derivation honestly in the version
    nibble, and the contracts admit one. It is not used because ``uuid5``
    mandates SHA-1 while this seed is hashed with SHA-256, and this id is a
    de-duplication key (see ``vault_materializer._latest_by_segment``): two
    segments sharing an id silently collapse into one. Trading the stronger
    digest for a truthful nibble is the wrong side of that trade, so the nibble
    stays inaccurate and this comment carries the provenance instead.
    """
    seed = f"aimeetings/segment/{meeting_id}/{index}/{start_ms}/{text}"
    return stable_uuid4(hashlib.sha256(seed.encode("utf-8")).digest())


def _as_milliseconds(value: Any, per_ms: int) -> int | None:
    """``value`` in milliseconds, or ``None`` when it is not a usable number.

    ``bool`` is an ``int`` in Python, so a payload carrying ``true`` would
    otherwise become offset 1ms — a plausible-looking placement invented from a
    flag.
    """
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    if isinstance(value, float) and value != value:  # NaN
        return None
    try:
        return int(round(value / per_ms))
    except (OverflowError, ValueError):
        return None


def _span(segment: Mapping[str, Any]) -> tuple[int, int] | None:
    """``(start_ms, end_ms)`` for a segment, or ``None`` when it is untimed."""
    for offset_key, duration_key, per_ms in _TIMING_KEYS:
        if offset_key not in segment:
            continue
        start_ms = _as_milliseconds(segment.get(offset_key), per_ms)
        if start_ms is None or start_ms < 0:
            # `start_ms` has `minimum: 0`. Clamping a negative offset to 0 would
            # invent a placement the provider never reported, so drop it.
            return None
        duration_ms = _as_milliseconds(segment.get(duration_key), per_ms)
        if duration_ms is None or duration_ms < 0:
            # A missing, unreadable or negative duration degrades to a point in
            # time. `end_ms < start_ms` is unrepresentable in the contract, so
            # an inverted span must never be constructed from one.
            duration_ms = 0
        return start_ms, start_ms + duration_ms
    return None


def _confidence(segment: Mapping[str, Any]) -> float | None:
    value = segment.get("confidence")
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    if not 0.0 <= float(value) <= 1.0:
        return None
    return float(value)


def final_transcript_segments(
    response: Any,
    *,
    meeting_id: str,
    provider_name: str,
    produced_at: str,
) -> list[dict[str, Any]]:
    """``final-transcript-segment-v1`` objects for one provider response.

    Returns ``[]`` — never a list of zeroes — when the response is not fast
    transcription output or carries no usable timing at all.
    """
    if provider_name != FAST_TRANSCRIPTION_PROVIDER:
        return []
    segments: list[dict[str, Any]] = []
    for index, (raw, text, number) in enumerate(numbered_transcript_segments(response)):
        if not text:
            continue
        span = _span(raw)
        if span is None:
            continue
        start_ms, end_ms = span
        item: dict[str, Any] = {
            "version": 1,
            "meeting_id": meeting_id,
            "segment_id": _stable_segment_id(meeting_id, index, start_ms, text),
            "authority": "authoritative",
            "source": FAST_TRANSCRIPTION_SOURCE,
            "provider_id": FAST_TRANSCRIPTION_PROVIDER_ID,
            "start_ms": start_ms,
            "end_ms": end_ms,
            "text": text,
            "produced_at": produced_at,
        }
        confidence = _confidence(raw)
        if confidence is not None:
            item["confidence"] = confidence
        if number is not None:
            # The session-local diarization tag, numbered exactly as the note
            # body numbers it, so "Speaker 2" in the note and "speaker-2" here
            # are the same person. It is never a cross-meeting identity.
            item["speaker_tag"] = f"speaker-{number}"
        segments.append(item)
    return segments


def untimed_transcript_segments(
    response: Any,
    *,
    meeting_id: str,
    provider_name: str,
    produced_at: str,
) -> list[dict[str, Any]]:
    """Text-bearing fast-transcription phrases that have no usable span."""
    if provider_name != FAST_TRANSCRIPTION_PROVIDER:
        return []
    segments: list[dict[str, Any]] = []
    for index, (raw, text, number) in enumerate(
        numbered_transcript_segments(response)
    ):
        if not text or _span(raw) is not None:
            continue
        seed = f"aimeetings/untimed-segment/{meeting_id}/{index}/{text}"
        item: dict[str, Any] = {
            "segment_id": stable_uuid4(
                hashlib.sha256(seed.encode("utf-8")).digest()
            ),
            "meeting_id": meeting_id,
            "text": text,
            "provider": provider_name,
            "produced_at": produced_at,
        }
        if number is not None:
            item["speaker_tag"] = f"speaker-{number}"
        segments.append(item)
    return segments


TIMING_OFFSET_KEYS: tuple[str, ...] = tuple(offset for offset, _d, _p in _TIMING_KEYS)
"""The offset key names this build recognises, for diagnostics."""


def untimed_text_segments(response: Any, *, provider_name: str) -> int:
    """How many text-bearing segments carried no usable timing.

    A missing sidecar is a normal state — plenty of responses genuinely have no
    timing — so its absence cannot be alarming on its own. That makes a wrong
    guess in :data:`_TIMING_KEYS` invisible: every span would be ``None``, no
    sidecar would be written, and the result is indistinguishable from a quiet
    meeting, on every job, forever.

    This is the distinguishing signal. A fast-transcription response that
    produced *words* but not one usable span is not a silent recording, it is a
    parse that missed. The caller can then say so out loud instead of writing
    nothing and moving on.

    Returns ``0`` for a response with no text at all, and for providers whose
    output this module does not emit for — neither is a symptom.
    """
    if provider_name != FAST_TRANSCRIPTION_PROVIDER:
        return 0
    return sum(
        1
        for raw, text, _number in numbered_transcript_segments(response)
        if text and _span(raw) is None
    )


def _srt_timestamp(milliseconds: int) -> str:
    """SubRip timestamps use a comma before milliseconds, not a decimal point."""
    value = max(0, milliseconds)
    hours, rem = divmod(value, 3_600_000)
    minutes, rem = divmod(rem, 60_000)
    seconds, millis = divmod(rem, 1000)
    return f"{hours:02d}:{minutes:02d}:{seconds:02d},{millis:03d}"


def _srt_milliseconds(value: Any) -> int | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    if isinstance(value, float) and value != value:  # NaN
        return None
    try:
        return int(round(value))
    except (OverflowError, ValueError):
        return None


def _srt_speaker_label(tag: Any) -> str:
    """Plain cue-prefix label for a segment speaker tag.

    SRT has no portable speaker metadata: some players ignore WebVTT-style voice
    spans and some render angle-bracket tags as markup. Prefixing the cue text
    with ``Speaker N:`` keeps the diarization visible in every subtitle tool
    while preserving the important boundary: ``speaker-1`` is a session-local
    label, not a person identity.
    """
    if not isinstance(tag, str) or not tag.strip():
        return ""
    cleaned = tag.strip()
    if cleaned.startswith("speaker-") and cleaned.removeprefix("speaker-").isdigit():
        return "Speaker " + cleaned.removeprefix("speaker-")
    return cleaned


def _srt_cue_text(segment: Mapping[str, Any]) -> str:
    raw = segment.get("text")
    if not isinstance(raw, str):
        return ""
    # A blank line terminates the cue, so empty transcript lines are removed
    # instead of being copied into the subtitle payload. Non-empty newlines are
    # kept: multi-line cues are valid and easier to read than one long line.
    lines = [line.strip() for line in raw.replace("\r", "\n").split("\n") if line.strip()]
    if not lines:
        return ""
    label = _srt_speaker_label(segment.get("speaker_tag"))
    if label:
        lines[0] = f"{label}: {lines[0]}"
    return "\n".join(lines)


def srt_from_segments(segments: Sequence[Mapping[str, Any]]) -> str:
    """Render authoritative timed transcript segments as SubRip text.

    The input is the same ``final-transcript-segment-v1`` sidecar the app reads,
    never the Markdown transcript, because the Markdown has already thrown away
    timing and speaker tags. Cues are numbered from the emitted cue list rather
    than from segment ids so skipped invalid spans cannot leave a hole. A zero or
    inverted duration is skipped: inventing a display length would make the file
    load, but it would attach words to a time range the provider never reported.
    """
    blocks: list[str] = []
    for segment in segments:
        if not isinstance(segment, Mapping):
            continue
        start = _srt_milliseconds(segment.get("start_ms"))
        end = _srt_milliseconds(segment.get("end_ms"))
        if start is None or end is None or start < 0 or end <= start:
            continue
        text = _srt_cue_text(segment)
        if not text:
            continue
        number = len(blocks) + 1
        blocks.append(
            f"{number}\n{_srt_timestamp(start)} --> {_srt_timestamp(end)}\n{text}"
        )
    return "\n\n".join(blocks) + ("\n" if blocks else "")


def _vtt_timestamp(milliseconds: int) -> str:
    """WebVTT timestamps use a decimal point before milliseconds."""
    value = max(0, milliseconds)
    hours, rem = divmod(value, 3_600_000)
    minutes, rem = divmod(rem, 60_000)
    seconds, millis = divmod(rem, 1000)
    return f"{hours:02d}:{minutes:02d}:{seconds:02d}.{millis:03d}"


def _escape_vtt(text: str) -> str:
    return (
        text.replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
        .replace("-->", "--&gt;")
    )


def _vtt_cue_text(segment: Mapping[str, Any]) -> str:
    raw = segment.get("text")
    if not isinstance(raw, str):
        return ""
    lines = [_escape_vtt(line.strip()) for line in raw.replace("\r", "\n").split("\n") if line.strip()]
    if not lines:
        return ""
    label = _srt_speaker_label(segment.get("speaker_tag"))
    if label:
        lines[0] = f"<v {_escape_vtt(label)}>{lines[0]}"
    return "\n".join(lines)


def vtt_from_segments(segments: Sequence[Mapping[str, Any]]) -> str:
    """Render authoritative timed transcript segments as WebVTT text.

    Mirrors ``srt_from_segments`` validation rules (skip missing, negative, zero,
    or inverted spans) while emitting standards-compliant ``WEBVTT`` headers,
    decimal millisecond timestamps, and ``<v Speaker N>`` voice spans.
    """
    blocks: list[str] = []
    for segment in segments:
        if not isinstance(segment, Mapping):
            continue
        start = _srt_milliseconds(segment.get("start_ms"))
        end = _srt_milliseconds(segment.get("end_ms"))
        if start is None or end is None or start < 0 or end <= start:
            continue
        text = _vtt_cue_text(segment)
        if not text:
            continue
        blocks.append(f"{_vtt_timestamp(start)} --> {_vtt_timestamp(end)}\n{text}")
    if not blocks:
        return "WEBVTT\n"
    return "WEBVTT\n\n" + "\n\n".join(blocks) + "\n"


def segments_json(segments: list[dict[str, Any]]) -> str:
    """The sidecar's on-disk form: a JSON array, newline-terminated."""
    return json.dumps(segments, ensure_ascii=False, indent=2) + "\n"
