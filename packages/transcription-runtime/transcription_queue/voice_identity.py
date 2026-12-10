"""Stable person identity for voice enrolment.

`people_store` keys a person's biometric data on their *name*: the sidecar path,
the lookup, and the note link are all derived from it. That makes a rename
destructive — correcting "Aki Lui" to "Aki Liu" orphans the voiceprint, and the
next enrolment silently creates a second person.

This module makes the name a mutable *attribute* of a person and introduces the
key: a `person_id`, minted once as a random UUIDv4. It is deliberately **not**
derived from the name (a name-derived id is just a slower version of the same
bug), and former names keep resolving so nothing has to be re-enrolled after a
correction.

The id lives in two places, on purpose:

* the machine-local registry written here, which is the lookup index; and
* ``person_id`` in the person note's frontmatter, which is what makes the vault
  portable — carried to a second machine, the notes still say who is who even
  though the registry and the encrypted store did not travel with them.

Nothing in this module stores, reads, or logs an embedding vector.

The person-id primitives themselves -- the key, the shape, minting, validation
and the frontmatter read/stamp -- are **not** defined here. They belong to
``person_identity``, which owns person identity in general; this module imports
them and re-exports its own spellings so its callers are unaffected. There is
one definition of "is this a person id", and it is not this file.
"""

from __future__ import annotations

import json
import os
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable

from .durable_io import replace_durably
from .core import PermanentError
from .people_store import utcnow, validate_person_name
# The person-id primitives, imported rather than redefined. `PERSON_ID_KEY` is
# a pure re-export -- unused in this file but part of this module's published
# surface, so it must not be "cleaned up" as an unused import.
from .person_identity import (
    PERSON_ID_KEY,
    is_person_id,
    mint_person_id,
    read_person_id,
    stamp_person_id,
    validate_person_id,
)

REGISTRY_SCHEMA_VERSION = 1

#: A person is one row; a registry with more rows than this is not a contact
#: list any more and is far more likely to be a corrupted or hostile file.
MAX_PEOPLE = 100_000
MAX_FORMER_NAMES = 64


def new_person_id() -> str:
    """This module's spelling of :func:`person_identity.mint_person_id`."""
    return mint_person_id()


def _nfc(name: str) -> str:
    return unicodedata.normalize("NFC", name)


@dataclass(frozen=True)
class PersonRecord:
    person_id: str
    display_name: str
    former_names: list[str] = field(default_factory=list)
    created_at: str = ""
    updated_at: str = ""

    def to_json(self) -> dict[str, Any]:
        return {
            "person_id": self.person_id,
            "display_name": self.display_name,
            "former_names": list(self.former_names),
            "created_at": self.created_at,
            "updated_at": self.updated_at,
        }


class PersonRegistry:
    """Name-to-id index, persisted as one owner-only JSON document.

    Kept as a whole-file rewrite rather than an append log because it is small
    (one short row per person) and because a rename has to update two indexes
    at once; a partially applied rename is the failure mode worth avoiding, and
    `os.replace` gives that for free.
    """

    def __init__(self, path: Path | str):
        self.path = Path(path)

    # --- loading ------------------------------------------------------------

    def _load(self) -> list[PersonRecord]:
        try:
            raw = self.path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return []
        except (OSError, UnicodeDecodeError) as exc:
            # Not "empty": an unreadable registry must stop the caller rather
            # than let it re-mint ids and orphan every enrolled voiceprint.
            raise PermanentError("person registry is unreadable") from exc
        try:
            payload = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise PermanentError("person registry is corrupt") from exc
        if not isinstance(payload, dict):
            raise PermanentError("person registry is corrupt")
        rows = payload.get("people")
        if rows is None:
            rows = []
        if not isinstance(rows, list) or len(rows) > MAX_PEOPLE:
            raise PermanentError("person registry is corrupt")

        records: list[PersonRecord] = []
        seen_ids: set[str] = set()
        seen_names: set[str] = set()
        for row in rows:
            record = _record_from_json(row)
            if record.person_id in seen_ids:
                raise PermanentError("person registry has a duplicate person_id")
            if record.display_name in seen_names:
                raise PermanentError("person registry has a duplicate name")
            seen_ids.add(record.person_id)
            seen_names.add(record.display_name)
            records.append(record)
        return records

    def _save(self, records: list[PersonRecord]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        try:
            os.chmod(self.path.parent, 0o700)
        except OSError:
            pass
        body = json.dumps(
            {"schema_version": REGISTRY_SCHEMA_VERSION,
             "people": [record.to_json() for record in records]},
            ensure_ascii=False, indent=2, sort_keys=False) + "\n"
        partial = self.path.with_name("." + self.path.name + ".partial")
        try:
            with partial.open("w", encoding="utf-8", newline="\n") as stream:
                stream.write(body)
                stream.flush()
                os.fsync(stream.fileno())
            os.chmod(partial, 0o600)
            replace_durably(partial, self.path)
        except OSError:
            partial.unlink(missing_ok=True)
            raise

    # --- reads --------------------------------------------------------------

    def people(self) -> list[PersonRecord]:
        return self._load()

    def get(self, person_id: str) -> PersonRecord | None:
        for record in self._load():
            if record.person_id == person_id:
                return record
        return None

    def resolve(self, name: str) -> PersonRecord | None:
        """Find a person by any name they have ever had.

        A current name always beats a former one: after A is renamed to B and a
        different person is later enrolled as A, "A" must mean the newcomer.
        """
        wanted = _nfc(str(name or "")).strip()
        if not wanted:
            return None
        records = self._load()
        for record in records:
            if record.display_name == wanted:
                return record
        for record in records:
            if wanted in record.former_names:
                return record
        return None

    # --- writes -------------------------------------------------------------

    def ensure(self, name: str) -> PersonRecord:
        """Return the person called ``name``, minting an id the first time.

        A name that is currently only a *former* name of somebody else does not
        match here: a former name is a hint for lookups, never a reservation,
        so a genuinely new person may claim it and gets their own id.
        """
        validated = validate_person_name(name)
        records = self._load()
        for record in records:
            if record.display_name == validated:
                return record
        now = utcnow()
        record = PersonRecord(
            person_id=new_person_id(),
            display_name=validated,
            former_names=[],
            created_at=now,
            updated_at=now,
        )
        records.append(record)
        # The newcomer now owns the name outright, so drop it from anyone
        # else's alias list rather than leaving two people answering to it.
        records = [
            _without_former(other, validated) if other.person_id != record.person_id
            else other
            for other in records
        ]
        self._save(records)
        return record

    def rename(self, person_id: str, new_name: str) -> PersonRecord:
        validate_person_id(person_id)
        validated = validate_person_name(new_name)
        records = self._load()
        index = next((i for i, r in enumerate(records) if r.person_id == person_id), None)
        if index is None:
            raise PermanentError("unknown person_id")
        for other in records:
            if other.person_id != person_id and other.display_name == validated:
                raise PermanentError("another person already uses that name")
        current = records[index]
        if current.display_name == validated:
            return current
        former = [n for n in current.former_names if n != validated]
        former.append(current.display_name)
        renamed = PersonRecord(
            person_id=current.person_id,
            display_name=validated,
            former_names=former[-MAX_FORMER_NAMES:],
            created_at=current.created_at,
            updated_at=utcnow(),
        )
        records[index] = renamed
        records = [
            _without_former(other, validated) if other.person_id != person_id else other
            for other in records
        ]
        self._save(records)
        return renamed

    def forget(self, person_id: str) -> bool:
        """Drop a person entirely. Used by consent withdrawal, where leaving
        the name-to-id mapping behind would keep a record of who was enrolled."""
        records = self._load()
        remaining = [r for r in records if r.person_id != person_id]
        if len(remaining) == len(records):
            return False
        self._save(remaining)
        return True

    # --- adoption of an existing name-keyed store ---------------------------

    def adopt(self, names: Iterable[str]) -> dict[str, str]:
        """Mint (or reuse) an id for each name. Returns ``{name: person_id}``."""
        return self.adopt_reporting(names)[0]

    def adopt_reporting(
        self, names: Iterable[str],
    ) -> tuple[dict[str, str], list[tuple[str, str]]]:
        """`adopt`, plus the names that could not be adopted and why.

        Refusals are *returned*, never swallowed. A silently dropped name is a
        person whose voiceprint would be left behind by a migration, which is
        precisely the data loss this whole slice exists to prevent.
        """
        mapping: dict[str, str] = {}
        rejected: list[tuple[str, str]] = []
        for raw in names:
            try:
                validated = validate_person_name(raw)
            except PermanentError as exc:
                rejected.append((str(raw), str(exc)))
                continue
            mapping[validated] = self.ensure(validated).person_id
        return mapping, rejected


def _without_former(record: PersonRecord, name: str) -> PersonRecord:
    if name not in record.former_names:
        return record
    return PersonRecord(
        person_id=record.person_id,
        display_name=record.display_name,
        former_names=[n for n in record.former_names if n != name],
        created_at=record.created_at,
        updated_at=record.updated_at,
    )


def _record_from_json(row: Any) -> PersonRecord:
    if not isinstance(row, dict):
        raise PermanentError("person registry is corrupt")
    person_id = row.get("person_id")
    if not is_person_id(person_id):
        raise PermanentError("person registry has an invalid person_id")
    display = row.get("display_name")
    if not isinstance(display, str) or not display.strip():
        raise PermanentError("person registry has an invalid display_name")
    raw_former = row.get("former_names") or []
    if not isinstance(raw_former, list) or len(raw_former) > MAX_FORMER_NAMES:
        raise PermanentError("person registry has invalid former_names")
    former = [_nfc(n) for n in raw_former if isinstance(n, str) and n.strip()]
    return PersonRecord(
        person_id=person_id,
        display_name=_nfc(display),
        former_names=former,
        created_at=str(row.get("created_at") or ""),
        updated_at=str(row.get("updated_at") or ""),
    )


# --- the portable anchor in the person note ---------------------------------
#
# Both of these are thin wrappers over `person_identity`. They exist because
# this module's callers expect *this* module's sentinel: `person_id_from_note`
# reports absence as None, while `person_identity.read_person_id` reports it as
# "". The two are interchangeable in a truthiness test and emphatically not in
# an `is None` test, so the wrapper converts deliberately and in one place
# rather than leaving each call site to guess.


def person_id_from_note(text: str) -> str | None:
    """Read ``person_id`` out of a person note's frontmatter, or None.

    Anything that is not a canonical UUIDv4 is reported as absent rather than
    returned: this value is used to build a path in the encrypted store, and a
    hand-edited note is an untrusted input like any other.

    **Nothing in the shipping code path calls this, and that is not a mistake.**
    Measured two independent ways: a repo-wide reference search finds only this
    definition, its tests, and ``docs/VOICE_IDENTITY.md``; and tracing the whole
    suite classifies every entry by whether a production frame sits beneath it:

        person_id_from_note      0 production    17 test-only   INERT
        apply_person_id         13 production     8 test-only   LIVE
        new_person_id           53 production     0 test-only   LIVE

    That third column is the point, and it is why the first row is a finding
    rather than an absence of measurement. A reachability trace reports zero
    both for code nothing depends on *and* for a layer the harness cannot drive
    at all -- the second is how a SwiftUI ``body``, the only consent path in the
    shipping app, traced zero across 3209 tests, because XCTest never renders.
    So a zero is only evidence when **a sibling in the same layer reads LIVE**.
    Here the siblings are two plain functions in this same file, called the same
    way, and both read LIVE; ``new_person_id`` is the sharper control, being
    driven *only* from production. The instrument was demonstrably able to say
    LIVE about this population and said INERT about this one function.

    The exhibit I first gave for that hazard was wrong in its attribution, and
    the correction is the more useful artefact. I offered
    ``voice_store.default_key_backend`` as platform gating: 1/1 hits on the
    ``sys.platform == "darwin"`` branch, 0/0 on "the ``keyring`` branch below
    it". The hit counts are real. The label is not -- ``import keyring`` sits
    *after* the gate, at the same indent, and the AST confirms the gate spans
    only lines 211-215. Forcing ``MacKeychainBackend()`` to raise on this macOS
    box reaches 216-219. Its zero means "the keychain path succeeded and
    returned early", not "this is Windows-only code".

    So platform is one member of a wider class: **any predicate upstream of a
    line that this environment happens to fix.** Those four lines have four
    different causes -- gate evaluated, live, shadowed by an earlier success,
    and shadowed *plus* missing an optional dependency (``keyring`` is declared
    ``sys_platform == 'win32'``, so line 220 needs the keychain to fail *and*
    the import to succeed, which cannot both happen here). All four causes read
    as the same integer. A same-function control proves the *function* ran; it
    does not say why a particular line inside it did not, and enumerating the
    shadowing conditions is manual work no counter does for you.

    Which is why the claim about *these* verdicts is made structurally rather
    than by counting: ``person_id_from_note``, ``apply_person_id`` and
    ``new_person_id`` contain **no branches and no try/except at all**. There is
    no upstream predicate for an environment to fix, so their traces cannot be
    shadowed the way line 217's was. (An earlier draft of this paragraph said
    "none of the four modules has such a gate", which was false -- ``voice_store``
    is one of the four and holds the gate the exhibit came from.)

    Two numbers corrected here rather than quietly amended, both the same class
    of error: this paragraph first reported ``new_person_id`` at 15, which
    reproduces at 53; and the exhibit above carried a false legend over true
    counts. In both cases the measurement was sound and the *description* of it
    was not -- which is the failure mode a reader cannot check without re-running
    the probe, so it is written down instead.

    It is the read half of the recovery affordance ``VOICE_IDENTITY.md``
    documents -- "an id can be recovered from the vault if the registry file is
    ever lost". That scenario has no automated trigger, so the function has no
    routine caller by design; the note *is* the backup, and this is how it is
    read back.

    The consequence worth stating: a dead-code pass sees no callers and deletes
    this, then sees ~8 failing tests that appear to test only the thing just
    deleted, and deletes those too. The suite would go green and the documented
    recovery path would be gone, with the docs still describing it. If this
    genuinely needs to go, ``VOICE_IDENTITY.md`` is the thing to reconcile
    first -- the tests are the specification here, not incidental coverage.
    """
    # read_person_id() yields "" or a valid UUIDv4, and a valid id is never
    # falsy, so `or None` is an exact translation of the sentinel.
    return read_person_id(text) or None


def apply_person_id(text: str, person_id: str) -> str:
    """Stamp ``person_id`` into the note, touching no other frontmatter key.

    Idempotent, so a re-enrolment does not churn the note and every
    hand-written key keeps its position and its bytes.
    """
    return stamp_person_id(text, person_id)
