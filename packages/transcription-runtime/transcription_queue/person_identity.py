"""Join a session-local speaker tag to a durable person in the Vault.

A diarization ``speaker_tag`` is session-local: "Speaker 1" in this meeting and
"Speaker 1" in the next one are not the same claim about the world. A person
note is durable. This module is the only place the two are joined, and it is
deliberately conservative about it, because the join has a consequence the user
lives with: a ``[[张三]]`` in a meeting note creates a backlink on 张三's profile
and makes that sentence part of his cross-meeting record. A wrong link is not a
cosmetic error -- it is a false statement filed in the user's second brain, and
it is typically discovered months later, if ever.

So the rule this module enforces is narrow and blunt:

    only evidence a human confirmed may produce a wikilink.

An unconfirmed voiceprint match is still *resolved* -- it is carried out as a
pending identity so the note can say "Speaker 2 · 声纹推测：李四（待确认）" -- but it
is never rendered as a link. Pending is visible and correctable. Wrong-and-
linked is neither.

Diarization evidence can never be confirmed, whatever it claims. The contract
(``speaker-identity-evidence-v1``) already forbids it, but the meeting journal
stores opaque payloads and does not validate them against contracts, so the
prohibition is re-applied here rather than assumed.

The durable half of the join is ``person_id``: a UUIDv4 written into the person
note's frontmatter. A name is not an identity -- people are renamed, and two
people share a name -- but the name is what a wikilink must address, so the
directory below is the ``person_id -> note name`` lookup and it is rebuilt from
the vault rather than cached anywhere durable.

This module is also the single source of truth for the person-id primitives
themselves -- the key, the shape, minting, validation, and the frontmatter
read/stamp. They live here rather than in ``voice_identity`` because a person
id is a fact about a *person*, not about a voice: voice enrolment is one
producer of person ids, the vault materializer is another, and neither owns the
concept. ``voice_identity`` imports them and keeps its own spellings as thin
wrappers. Depending in this direction is also the only one that works --
``voice_identity`` already reaches ``people_store``, which imports this module.

Nothing here reads, writes or logs a voice embedding.
"""

from __future__ import annotations

import json
import re
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence

from . import people_store
from .core import (
    PermanentError,
    _fm_plain,
    _fm_scalar,
    _set_fm_scalar,
    build_people_index,
    join_frontmatter,
    split_frontmatter,
)

# The journal event type carrying `SpeakerIdentityEvidence v1` payloads.
EVIDENCE_EVENT_TYPE = "speaker_identity_evidence"

# Frontmatter key holding a person note's durable identity.
PERSON_ID_KEY = "person_id"

# Same patterns the contract pins, restated so a malformed payload is dropped
# here instead of reaching the renderer.
_UUID4_RE = re.compile(
    r"^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$"
)
_TAG_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")

METHODS = ("diarization", "voiceprint", "manual")
# Ranking within one confirmation level. A human typing a name outranks a
# cosine similarity, which outranks clustering that carries no identity at all.
_METHOD_RANK = {"diarization": 0, "voiceprint": 1, "manual": 2}

# A person directory is rebuilt per materialization; this bounds the work a
# pathological vault can impose on one request.
MAX_DIRECTORY_ENTRIES = 20000


def is_uuid4(value: Any) -> bool:
    """True only for a canonical lowercase UUIDv4 string."""
    return isinstance(value, str) and bool(_UUID4_RE.fullmatch(value))


def is_person_id(value: Any) -> bool:
    """True when ``value`` can be a durable person identity.

    Structurally identical to :func:`is_uuid4` and named separately on purpose:
    a call site checking an idempotency key and a call site checking a person
    identity are not the same assertion, and one day they may not share a
    shape.
    """
    return is_uuid4(value)


def mint_person_id() -> str:
    return str(uuid.uuid4())


def validate_person_id(value: Any) -> str:
    """Return ``value`` unchanged, or raise when it is not a person id.

    The raising counterpart to :func:`is_person_id`, for the call sites that
    cannot carry on without an id -- notably the encrypted voiceprint store,
    which derives a filename from it. Sharing one definition of validity with
    :func:`is_person_id` is the point: a checker and a validator that can drift
    apart eventually do, and the drift shows up as a path built from a value
    something else already rejected.
    """
    if not is_person_id(value):
        raise PermanentError("invalid person_id")
    return value


def read_person_id(text: str) -> str:
    """The person id declared by a note's frontmatter, or '' when absent.

    Strict: the value must be a canonical UUIDv4 once its quoting is removed
    the way YAML would remove it. Anything else reads as absent, so nothing
    malformed is ever *trusted*. Callers that must not lose a recoverable id
    should consult :func:`recover_person_id` before concluding it is missing.

    **The strictness is load-bearing; do not relax it.** :func:`ensure_person_id`
    consults this function first and returns early when it answers, so whatever
    this accepts is what the caller gets and :func:`recover_person_id` never
    runs. Relaxing this therefore does not make the reader *more forgiving* --
    it silently switches repair off and hands the damaged rendering downstream,
    where ``voice_store.VoiceStore.path_for`` refuses it.

    The tempting relaxation is case, and the argument for it is sitting three
    functions below in :func:`recover_person_id`: RFC 4122 makes UUIDs
    case-insensitive, so ``3F2504E0-...`` is the same id. That is true, and it
    is why *recovery* accepts case -- but recovery lowercases what it accepts
    and rewrites the note, and this function does neither. Tolerate case in
    :func:`recover_person_id`, refuse it here.

    Guarded by ``test_case_recovery_normalises_to_lowercase_in_the_note`` and
    ``test_an_uppercase_id_is_recovered_not_reminted``, which are named for
    recovery and will fail for an edit made here -- verified by mutation, not
    assumed.
    """
    fm_lines, _ = split_frontmatter(text)
    if fm_lines is None:
        return ""
    value = _fm_plain(fm_lines, PERSON_ID_KEY)
    return value if is_person_id(value) else ""


def _loose_unquote(raw: str) -> str:
    """Strip surrounding whitespace and any run of quote characters.

    Unlike ``_fm_plain`` this does not require the quotes to balance, so it
    repairs ``"<uuid>`` and ``""<uuid>""`` as well as ``"<uuid>"``.
    """
    return raw.strip().strip("\"'").strip()


def recover_person_id(text: str) -> str:
    """The person id a note *means* despite rendering damage, or ''.

    Strictness about what to trust and strictness about what to throw away are
    different things, and conflating them loses data. A person note is a file
    the user edits by hand -- that is the whole premise of an Obsidian-first
    app -- and a hand-edit routinely leaves a quote unbalanced or the id in the
    case some other tool produced it. The value is still unambiguously a
    UUIDv4; only the way it is written is damaged.

    Discarding it is not a safe default, because the id names the sealed
    voiceprint record on disk. Treating a repairable note as having no id
    causes a fresh one to be minted over it, and the enrolment under the old id
    becomes unreachable with nothing reported.

    Two kinds of damage are repaired, and they are the same kind of thing:

    * **quoting** -- ``"<uuid>`` and ``""<uuid>""`` are one id punctuated
      badly; and
    * **case** -- RFC 4122 makes UUIDs case-insensitive on input and lowercase
      only on output, so ``3F2504E0-...`` is not a different id, it is the same
      id rendered the way Windows tooling tends to render it.

    Neither is ambiguous. :func:`validate_person_id` refuses a non-canonical
    id, so a record can never be *named* with damaged rendering, so recovery
    can only ever resolve to the canonical record that actually exists.

    What this never does is *search*. It repairs how the value was written and
    nothing else: ``person_id: see <uuid>`` is a sentence, not damaged
    rendering, and adopting an id out of prose would be a guess about identity
    rather than a repair. Because only a token that is already a complete
    UUIDv4 is considered, lowercasing cannot widen that guard.
    """
    fm_lines, _ = split_frontmatter(text)
    if fm_lines is None:
        return ""
    raw = _fm_scalar(fm_lines, PERSON_ID_KEY)
    if raw is None:
        return ""
    candidate = _loose_unquote(raw)
    if is_person_id(candidate):
        return candidate
    lowered = candidate.lower()
    return lowered if is_person_id(lowered) else ""


def stamp_person_id(text: str, person_id: str) -> str:
    """Write ``person_id`` into the note, touching no other frontmatter key.

    Idempotent, so re-stamping does not churn the note: every hand-written key
    keeps its position and its bytes, and a note without a frontmatter block
    gains one. The id is validated first, because this is the only writer of
    the durable anchor and a malformed value written here is read back by
    everything downstream.
    """
    validate_person_id(person_id)
    fm_lines, body = split_frontmatter(text)
    if fm_lines is None:
        fm_lines, body = [], text.lstrip("\n")
    fm_lines = _set_fm_scalar(fm_lines, PERSON_ID_KEY, json.dumps(person_id))
    return join_frontmatter(fm_lines, body)


def ensure_person_id(text: str) -> tuple[str, str]:
    """Return ``(text, person_id)``, minting an id only when nothing is there.

    Three cases, and the ordering between them is the point:

    1. The note declares a readable id -- return it untouched.
    2. The note declares an id whose *rendering* is damaged -- bad quoting, or
       a non-canonical case -- but which is unambiguously a UUIDv4. Recover it
       and re-stamp it canonically. The link to the sealed voiceprint survives,
       and the note is normalised so the same edit cannot trigger this path
       twice.
    3. The note declares nothing usable -- mint.

    Case 2 exists because minting is the destructive branch: the id names the
    encrypted voiceprint record, so replacing a recoverable one silently
    orphans the user's enrolment. Case 3 is safe by contrast, because a sealed
    record's filename is a *validated* canonical UUIDv4 -- a value containing
    no UUID at all can never have named an existing record, so there is nothing
    to orphan.

    Every other byte of the note -- including the order of the user's own
    frontmatter keys -- is preserved.
    """
    existing = read_person_id(text)
    if existing:
        return text, existing
    recovered = recover_person_id(text)
    if recovered:
        return stamp_person_id(text, recovered), recovered
    minted = mint_person_id()
    return stamp_person_id(text, minted), minted


@dataclass(frozen=True)
class SpeakerIdentity:
    """What the journal lets us say about one speaker tag, and how strongly."""

    speaker_tag: str
    person_id: str
    name: str
    method: str
    confidence: float
    confirmed: bool

    @property
    def linkable(self) -> bool:
        """Whether this identity may be rendered as a ``[[wikilink]]``.

        Requires both a human confirmation and a name in the vault: linking a
        confirmed but unknown ``person_id`` would address ``[[<uuid>]]`` and
        create a junk note the user never asked for.
        """
        return self.confirmed and bool(self.name)


class PersonDirectory:
    """``person_id -> person note name``, as it exists in the vault right now."""

    def __init__(self, names: Mapping[str, str] | None = None) -> None:
        self._names: dict[str, str] = {}
        for person_id, name in (names or {}).items():
            if is_person_id(person_id) and isinstance(name, str) and name:
                self._names[person_id] = name

    def __len__(self) -> int:
        return len(self._names)

    def name_for(self, person_id: Any) -> str:
        return self._names.get(person_id, "") if isinstance(person_id, str) else ""

    @classmethod
    def from_index(cls, entries: Iterable[Mapping[str, Any]]) -> "PersonDirectory":
        """Build from ``core.build_people_index`` output.

        Two notes claiming one id is a user-visible mistake, not something to
        guess at; the first in the index's sorted order wins so the rendered
        note is at least deterministic across runs.
        """
        names: dict[str, str] = {}
        for entry in entries:
            person_id = entry.get("person_id")
            name = entry.get("name")
            if not is_person_id(person_id) or not isinstance(name, str) or not name:
                continue
            names.setdefault(person_id, name)
            if len(names) >= MAX_DIRECTORY_ENTRIES:
                break
        return cls(names)

    @classmethod
    def from_vault(cls, root: Path | str, people_dir: str = "") -> "PersonDirectory":
        """Scan a vault's person notes. A missing or unreadable vault is empty.

        Materialization must never fail because the person directory could not
        be read -- an unresolvable speaker renders as its bare tag, which is
        exactly the pre-Phase-5 behaviour.
        """
        try:
            entries = build_people_index(Path(root), extra_dirs=_extra_dirs(people_dir))
        except (OSError, ValueError):
            return cls({})
        return cls.from_index(entries)


def _extra_dirs(people_dir: str) -> tuple[str, ...]:
    """A configured people directory, when it is a safe vault-relative path.

    Delegates to :func:`people_store.configured_people_extra_dirs` rather than
    restating the rule. The two had already drifted: judging absoluteness
    *after* stripping the leading slash let ``/opt/People`` through here while
    the other copy rejected it, so the same configuration was safe on one path
    and an escape on the other.
    """
    return people_store.configured_people_extra_dirs({"people_dir": people_dir})


def _valid_evidence(payload: Any) -> dict[str, Any] | None:
    """Structurally validate one evidence payload, or return None.

    Deliberately total: any shape that is not exactly what the contract
    describes is dropped. Evidence is advisory, so dropping a malformed one
    costs a link; trusting it costs a wrong link.
    """
    if not isinstance(payload, Mapping):
        return None
    tag = payload.get("speaker_tag")
    person_id = payload.get("person_id")
    method = payload.get("method")
    confidence = payload.get("confidence")
    confirmed = payload.get("confirmed_by_human")
    if not isinstance(tag, str) or not _TAG_RE.fullmatch(tag):
        return None
    if not is_person_id(person_id):
        return None
    if method not in METHODS:
        return None
    if isinstance(confidence, bool) or not isinstance(confidence, (int, float)):
        return None
    if not 0 <= float(confidence) <= 1:
        return None
    if not isinstance(confirmed, bool):
        return None
    # The contract forbids this; the journal cannot enforce it. Coerce rather
    # than reject, so a client bug degrades a claim instead of erasing it.
    if method == "diarization":
        confirmed = False
    return {
        "speaker_tag": tag,
        "person_id": person_id,
        "method": method,
        "confidence": float(confidence),
        "confirmed_by_human": confirmed,
    }


def _strength(row: Mapping[str, Any], seq: int) -> tuple[int, int, int, float, int]:
    """Total order over evidence for one tag; the maximum wins.

    Confirmation dominates everything, so no accumulation of machine confidence
    can retract a human decision.

    Among human-confirmed evidence **recency dominates and confidence is not
    consulted**. The score on a confirmation describes how the match was found,
    not how certain the person is; a user correcting a speaker is stating a
    fact. Ranking confirmations by confidence (or by method) would let an
    earlier, wrong, higher-scoring confirmation outlive the correction meant to
    replace it -- a wrong ``[[link]]`` surviving its own fix, which is the worst
    outcome this module has.

    Among unconfirmed evidence there is no human decision to respect, so the
    better guess wins: stronger method, then higher confidence, then later.
    """
    confirmed = 1 if row["confirmed_by_human"] else 0
    return (
        confirmed,
        # Only a human decision is ranked by recency; a guess is ranked on its
        # merits, so a stale strong guess is not displaced by a fresh weak one.
        seq if confirmed else 0,
        _METHOD_RANK[row["method"]],
        row["confidence"],
        seq,
    )


def resolve_identities(
    events: Sequence[Mapping[str, Any]],
    directory: PersonDirectory | None = None,
) -> dict[str, SpeakerIdentity]:
    """The best identity claim per speaker tag, from a meeting's event stream.

    Several tags mapping to one person is allowed and expected: diarization
    routinely splits one voice across tags, and collapsing them onto one person
    is the correct reading, not a conflict.
    """
    directory = directory or PersonDirectory({})
    best: dict[str, tuple[tuple[int, int, float, int], dict[str, Any]]] = {}
    for event in events:
        if not isinstance(event, Mapping):
            continue
        if event.get("event_type") != EVIDENCE_EVENT_TYPE:
            continue
        row = _valid_evidence(event.get("payload"))
        if row is None:
            continue
        seq = event.get("seq", 0)
        seq = seq if isinstance(seq, int) and not isinstance(seq, bool) else 0
        strength = _strength(row, seq)
        current = best.get(row["speaker_tag"])
        if current is None or strength > current[0]:
            best[row["speaker_tag"]] = (strength, row)
    return {
        tag: SpeakerIdentity(
            speaker_tag=tag,
            person_id=row["person_id"],
            name=directory.name_for(row["person_id"]),
            method=row["method"],
            confidence=row["confidence"],
            confirmed=row["confirmed_by_human"],
        )
        for tag, (_strength_value, row) in sorted(best.items())
    }


def confirmed_identities(
    identities: Mapping[str, SpeakerIdentity]
) -> list[SpeakerIdentity]:
    """Linkable identities, ordered by tag so a render is deterministic."""
    return [identity for _tag, identity in sorted(identities.items())
            if identity.linkable]


def pending_identities(
    identities: Mapping[str, SpeakerIdentity]
) -> list[SpeakerIdentity]:
    """Identities a human still has to confirm, ordered by tag."""
    return [identity for _tag, identity in sorted(identities.items())
            if not identity.linkable]


__all__ = [
    "EVIDENCE_EVENT_TYPE",
    "METHODS",
    "PERSON_ID_KEY",
    "PersonDirectory",
    "SpeakerIdentity",
    "confirmed_identities",
    "ensure_person_id",
    "is_person_id",
    "is_uuid4",
    "mint_person_id",
    "pending_identities",
    "read_person_id",
    "recover_person_id",
    "resolve_identities",
    "stamp_person_id",
    "validate_person_id",
]
