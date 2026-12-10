"""Answer a question about meetings, and be able to prove the answer.

The runtime could already answer questions about a single finished job's
transcript. The answer came back as prose with nothing behind it: no meeting,
no timestamp, no line it was drawn from. That is fine for a summary a person
skims and forgets, and wrong for the thing this is used for — being asked in
the middle of a meeting what was agreed last time, and repeating the answer out
loud to other people.

So consultation here is retrieval-first and citation-enforced. Evidence is
gathered from the journals by :mod:`meeting_search`, handed to the model with a
stable label per passage, and the model is required to say which labels each
claim rests on. Labels that do not exist in the evidence are not quietly
dropped: a model that invents ``[E9]`` has invented a source, and the caller is
told so, because a fabricated citation is more dangerous than a missing one —
it is exactly as convincing as a real one.

Nothing here writes to the vault or stores a conversation. A consultation is a
question about the record, not a change to it.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

from .meeting_search import Excerpt, MAX_QUERY_LENGTH, search

MAX_EVIDENCE = 12
"""Passages sent to the model.

Bounded because the answer degrades in both directions: too little and the
model is forced to guess, too much and the relevant passage competes with
filler that merely mentions the same words.
"""

VAULT_EVIDENCE_SHARE = 0.34
"""How much of the evidence budget the vault may take.

Requirement 7 asks two questions at once — 会中内容 (what was just said) and
背景 (what is already known). Those live in different corpora, and letting them
compete for one budget on raw score means the loser disappears entirely: a
recording in progress produces hundreds of caption passages and would crowd out
the one note that explains who the person on the call is.

A share rather than a fixed count so a small evidence budget is not spent
entirely on background. The vault never takes more than a third, because the
question is being asked *during* a meeting and the meeting is still the subject.
"""

_REF_RE = re.compile(r"\[(E\d+)\]")

_SYSTEM_PROMPT = (
    "You answer questions about meetings and the user's notes using only the "
    "numbered evidence provided. Evidence labelled `meeting=` was spoken or "
    "captured during a recording; evidence labelled `note=` was written by the "
    "user in their own notes. Do not present one as the other. Every claim "
    "must rest on evidence. Cite it inline as [E1], "
    "[E2], and so on, immediately after the claim it supports. Never cite a "
    "label that is not in the evidence. If the evidence does not answer the "
    "question, say so plainly and cite nothing — an honest 'the record does "
    "not say' is the correct answer, and guessing is not. Reply with JSON "
    'only: {"answer": "...", "citations": ["E1", "E2"]}'
)


@dataclass(frozen=True)
class EvidenceItem:
    """One passage, under the label the model is asked to cite it by."""

    ref: str
    excerpt: Excerpt

    def as_public(self) -> dict[str, Any]:
        return {"ref": self.ref, **self.excerpt.as_public()}


class ConsultationError(RuntimeError):
    """The consultation could not be performed at all."""


def build_evidence(excerpts: Sequence[Excerpt]) -> list[EvidenceItem]:
    """Label passages ``E1..En`` in the order they will be shown to the model.

    Labels are positional and have no meaning outside one consultation, which
    is why they are never persisted: an answer is returned together with the
    evidence it was given, so a citation is resolved against that same
    response rather than looked up later against a list that has since moved.
    """
    return [
        EvidenceItem(ref=f"E{index}", excerpt=excerpt)
        for index, excerpt in enumerate(excerpts[:MAX_EVIDENCE], start=1)
    ]


def _timecode(offset_ms: int) -> str:
    seconds, _ = divmod(max(offset_ms, 0), 1000)
    minutes, second = divmod(seconds, 60)
    hour, minute = divmod(minutes, 60)
    return f"{hour:02d}:{minute:02d}:{second:02d}"


def render_evidence(items: Sequence[EvidenceItem]) -> str:
    """The evidence block, one labelled line per passage.

    The meeting id and offset travel with the text so the model can answer
    "when" and "in which meeting" from the evidence itself rather than being
    asked to remember an ordering.

    A vault passage is labelled with its note instead. It must not be given a
    meeting id it does not have: the model would then attribute a sentence the
    user typed in a note to a meeting where nobody said it, and the citation
    would look exactly as solid as a real one.
    """
    lines = []
    for item in items:
        excerpt = item.excerpt
        if excerpt.is_vault:
            where = f" line={excerpt.note_line}" if excerpt.note_line else ""
            lines.append(
                f"[{item.ref}] note={excerpt.note_path}{where} "
                f"source={excerpt.source} {excerpt.text}"
            )
            continue
        who = f" {excerpt.speaker}:" if excerpt.speaker else ""
        lines.append(
            f"[{item.ref}] meeting={excerpt.meeting_id} "
            f"at={_timecode(excerpt.media_offset_ms)} "
            f"source={excerpt.source}{who} {excerpt.text}"
        )
    return "\n".join(lines)


def _parse_reply(content: str) -> tuple[str, list[str]]:
    """The model's answer and the labels it claims to have used.

    Models wrap JSON in code fences, and they occasionally answer in prose
    despite being asked not to. Prose is not treated as a failure: the inline
    ``[E1]`` markers are the citations that matter, and they are recovered from
    the text either way, so a non-conforming reply degrades to a cited answer
    rather than to no answer.
    """
    candidate = content.strip()
    if candidate.startswith("```"):
        lines = candidate.splitlines()
        if len(lines) >= 3 and lines[-1].strip() == "```":
            candidate = "\n".join(lines[1:-1])
            if candidate.lstrip().lower().startswith("json"):
                candidate = candidate.lstrip()[4:].lstrip()

    answer = content.strip()
    claimed: list[str] = []
    try:
        parsed = json.loads(candidate)
    except json.JSONDecodeError:
        parsed = None
    if isinstance(parsed, Mapping):
        if isinstance(parsed.get("answer"), str):
            answer = parsed["answer"].strip()
        raw = parsed.get("citations")
        if isinstance(raw, list):
            claimed = [value.strip() for value in raw if isinstance(value, str)]

    # Inline markers are authoritative for what the *answer text* asserts, so
    # they are collected even when a citations array was supplied — a claim
    # marked [E4] in the prose is a claim about E4 whether or not the array
    # remembered to list it.
    for match in _REF_RE.findall(answer):
        if match not in claimed:
            claimed.append(match)
    return answer, claimed


def _default_ask(config: Mapping[str, Any], system: str, user: str) -> str:
    """Send one prompt through the configured ``ai_draft`` provider.

    Imported lazily: ``core`` is the heavy module that owns provider
    configuration and HTTP, and importing it at module scope would make this
    module unusable in the tests that exercise ranking and citation checking
    without any provider at all.
    """
    from .core import ProviderError, ai_response_text, auth_headers, request_json

    settings = config.get("ai_draft", {})
    if str(settings.get("provider") or "litellm") != "litellm":
        raise ConsultationError("ai_draft.provider must be litellm")
    for key in ("endpoint", "model"):
        if not settings.get(key):
            raise ConsultationError(f"ai_draft.{key} is required")
    payload: dict[str, Any] = {
        "model": settings["model"],
        "messages": [
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ],
    }
    if "temperature" in settings:
        payload["temperature"] = float(settings["temperature"])
    try:
        response = request_json(
            settings["endpoint"],
            {
                **auth_headers(settings, "ai_draft", "AI Draft"),
                "Content-Type": "application/json",
            },
            json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            int(settings.get("timeout_seconds", 300)),
        )
    except ProviderError as exc:
        raise ConsultationError(str(exc)) from exc
    return ai_response_text(response)


def gather_evidence(
    config: Mapping[str, Any],
    question: str,
    *,
    state_dir: Path | str,
    meeting_ids_filter: Sequence[str] | None = None,
    limit: int = MAX_EVIDENCE,
    include_vault: bool = True,
) -> tuple[list[Excerpt], dict[str, Any]]:
    """Journal passages and, unless disabled, background from the vault.

    Returns the merged evidence plus a coverage report, because a vault scan
    that stopped at its bound must be visible: an answer of "the record does not
    say" is only honest if we actually looked at the whole record, and a caller
    that cannot tell the difference will present a truncated search as a
    conclusive one.

    The two corpora are gathered under separate budgets and then merged, rather
    than pooled and ranked together. Both use the same tf-idf over the same
    tokenizer, so their scores are comparable — but comparability is not the
    problem. Volume is: a live meeting produces far more matching passages than
    a vault does, so a single pool answers 内容 well and drops 背景 entirely,
    which is precisely the half requirement 7 says is missing today.
    """
    budget = max(1, limit)
    vault_budget = int(budget * VAULT_EVIDENCE_SHARE) if include_vault else 0
    journal_budget = budget - vault_budget

    excerpts = list(
        search(state_dir, question, meeting_ids_filter=meeting_ids_filter,
               limit=max(1, journal_budget))
    )
    coverage: dict[str, Any] = {"journalPassages": len(excerpts)}

    if vault_budget <= 0:
        coverage["vault"] = {"searched": False}
        return excerpts, coverage

    from .vault_search import search_vault

    hits, report = search_vault(dict(config), question, limit=vault_budget)
    coverage["vault"] = {"searched": True, **report.as_public()}
    for hit in hits:
        excerpts.append(
            Excerpt(
                meeting_id="",
                event_id="",
                seq=hit.line,
                source=hit.source_label,
                media_offset_ms=0,
                text=hit.text,
                score=hit.score,
                note_path=hit.note_path,
                note_line=hit.line,
                note_target_id=hit.target_id,
            )
        )
    return excerpts, coverage


def consult(
    config: Mapping[str, Any],
    question: str,
    *,
    state_dir: Path | str | None = None,
    meeting_ids_filter: Sequence[str] | None = None,
    limit: int = MAX_EVIDENCE,
    excerpts: Sequence[Excerpt] | None = None,
    include_vault: bool = True,
    ask: Callable[[Mapping[str, Any], str, str], str] | None = None,
) -> dict[str, Any]:
    """Answer ``question`` from the meeting record, with its sources attached.

    ``excerpts`` lets a caller supply its own evidence; otherwise the journals
    and the user's vault are searched. ``meeting_ids_filter`` narrows the
    journal half — a single id is "ask about this meeting", ``None`` is "ask
    about everything I have". ``include_vault=False`` restricts the answer to
    what was recorded, which is the right scope for "what did we just say".

    Returns the answer together with the evidence it was given and the
    citations that survived checking. ``grounded`` is false when nothing the
    model said can be traced back, and ``unsupportedRefs`` lists labels it
    cited that were never supplied. Neither is an exception, because both are
    answers a user needs to see rather than errors to retry: "the record does
    not say" is useful, and "this answer cites a source that does not exist" is
    the single most important thing the caller can be told.
    """
    asked = (question or "").strip()
    if not asked:
        raise ConsultationError("question is required")
    if len(asked) > MAX_QUERY_LENGTH:
        raise ConsultationError(f"question exceeds {MAX_QUERY_LENGTH} characters")

    coverage: dict[str, Any] = {}
    if excerpts is None:
        if state_dir is None:
            raise ConsultationError("state_dir is required when excerpts are not supplied")
        excerpts, coverage = gather_evidence(
            config, asked, state_dir=state_dir,
            meeting_ids_filter=meeting_ids_filter, limit=limit,
            include_vault=include_vault,
        )
    items = build_evidence(excerpts)

    if not items:
        # Not an error, and deliberately not a model call: with no evidence the
        # only honest answer is that there is none, and asking anyway would
        # invite exactly the unsourced prose this module exists to prevent.
        return {
            "question": asked,
            "answer": "现有会议记录中没有与该问题相关的内容。",
            "grounded": False,
            "citations": [],
            "unsupportedRefs": [],
            "evidence": [],
            "coverage": coverage,
        }

    user_prompt = f"Evidence:\n{render_evidence(items)}\n\nQuestion: {asked}"
    answer_mode = "answer"
    try:
        content = (ask or _default_ask)(config, _SYSTEM_PROMPT, user_prompt)
    except ConsultationError:
        if ask is not None:
            raise
        # Retrieval is already complete and useful. Missing/misconfigured model
        # credentials must not discard the evidence and turn "search my current
        # meeting" into a dead 400. The caller renders the passages and labels
        # this as retrieval-only rather than pretending a model answered.
        answer_mode = "retrieval_only"
        content = json.dumps({
            "answer": "AI 回答暂不可用，已返回最相关的会议与笔记原文。",
            "citations": [],
        }, ensure_ascii=False)
    answer, claimed = _parse_reply(content)

    by_ref = {item.ref: item for item in items}
    citations = [by_ref[ref].as_public() for ref in claimed if ref in by_ref]
    unsupported = [ref for ref in claimed if ref not in by_ref]

    return {
        "question": asked,
        "answer": answer,
        "grounded": bool(citations) and not unsupported,
        "citations": citations,
        "unsupportedRefs": unsupported,
        "evidence": [item.as_public() for item in items],
        "coverage": coverage,
        "mode": answer_mode,
    }
