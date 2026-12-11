"""Check the schemas as schemas, using a real draft-2020-12 implementation.

Every other test in this package reads the schema files with hand-rolled
validators. Those answer "does this JSON say what I think it says"; they cannot
answer "is this a valid draft-2020-12 schema, and would a real validator agree
with my fixtures". A hand-rolled reader is happy with a schema that a real
implementation rejects, and happy with an `if/then` that a real implementation
never applies.

This check was previously run once, by hand, in a throwaway virtualenv that was
then deleted. That makes it the strongest claim in the Phase 2 PR and the only
one no reader can re-derive -- so it is written down here instead.

`jsonschema` is deliberately not a dependency of this package; the contracts
must be readable with the standard library alone. So this module skips when it
is absent, and says so. A skip is honest: it appears in the run summary as
`skipped=N` rather than passing silently.

    python3 -m pip install jsonschema && python3 -m unittest discover -s tests
"""

from __future__ import annotations

import copy
import json
import unittest
import uuid
from pathlib import Path

try:
    from jsonschema import Draft202012Validator
except ImportError:  # pragma: no cover - exercised by its absence
    Draft202012Validator = None

PACKAGE = Path(__file__).resolve().parent.parent
SCHEMAS = PACKAGE / "schemas"
FIXTURES = PACKAGE / "fixtures"

REASON = (
    "jsonschema is not installed; it is deliberately not a dependency. "
    "Install it to run this check: python3 -m pip install jsonschema"
)


def _schema_for(fixture: Path, stems: dict[str, Path]) -> Path | None:
    """Map a fixture to its schema by longest stem prefix.

    Fixtures are named `<schema-stem>-<variant>.json`, and the variant may
    itself contain hyphens, so the match has to be longest-first: both
    `recording-sidecar-v2` and `recording-sidecar-v3` prefix nothing of each
    other, but `meeting-event-v1` is a prefix of no schema *except* itself only
    because the comparison is done on the full stem.
    """
    for stem in sorted(stems, key=len, reverse=True):
        if fixture.stem == stem or fixture.stem.startswith(stem + "-"):
            return stems[stem]
    return None


# Each case takes a valid fixture and breaks exactly one stated invariant. The
# point is not that the mutation is wrong -- it is that a *real* validator, not
# this package's hand-rolled one, is what notices.
NEGATIVE_CASES: tuple[tuple[str, str, str], ...] = (
    ("speaker-identity-evidence-v1-diarization.json", "confirmed_diarization",
     "diarization can never be confirmed_by_human"),
    ("live-caption-event-v1-partial.json", "promote_authority",
     "a live caption may not claim to be authoritative"),
    ("live-caption-event-v1-partial.json", "add_person_id",
     "a caption may not carry a person_id"),
    ("final-transcript-segment-v1-valid.json", "realtime_source",
     "a final segment may not come from the realtime path"),
    ("transcription-error-v1-fast.json", "drop_path",
     "an error must say which path it came from"),
    ("transcription-error-v1-fast.json", "add_fallback",
     "no contract may carry a fallback-shaped field"),
    ("transcription-metrics-v1-fast.json", "mixed_paths",
     "metrics carry exactly one path's block"),
    ("transcription-metrics-v1-fast.json", "drop_block",
     "metrics must carry the block its path names"),
    ("meeting-context-event-v1-valid.json", "negative_offset",
     "a media offset may not be negative"),
    ("meeting-summary-v1-valid.json", "unreviewed_summary",
     "a summary that reaches the vault must be one a human approved"),
    ("meeting-summary-v1-valid.json", "empty_summary",
     "an empty summary is an absent one and may not be published"),
    ("meeting-summary-v1-valid.json", "zeroth_revision",
     "summary revisions are numbered from one, so 0 cannot order anything"),
    ("quick-note-v1-inbox.json", "empty_note",
     "a note with no text is a misfired hot key, not a note"),
    ("quick-note-v1-inbox.json", "unknown_source",
     "an unlisted capture source would make typed and recognised text indistinguishable"),
    ("quick-note-v1-inbox.json", "uuid5_note_id",
     "the note id is also the journal idempotency key, which admits v4 only"),
)


def _mutate(document: dict, case: str) -> dict:
    broken = copy.deepcopy(document)
    if case == "confirmed_diarization":
        broken["method"] = "diarization"
        broken["confirmed_by_human"] = True
    elif case == "promote_authority":
        broken["authority"] = "authoritative"
    elif case == "add_person_id":
        broken["person_id"] = "11111111-1111-4111-8111-111111111111"
    elif case == "realtime_source":
        # A genuine member of LiveCaptionEvent's realtime `source` enum, not an
        # arbitrary string: the claim is that the *realtime path* is refused
        # here, and a nonsense value would be refused whatever the invariant.
        broken["source"] = "azure_speech_realtime"
    elif case == "drop_path":
        broken.pop("path", None)
    elif case == "add_fallback":
        # The fixture is a fast-path error, so the fallback this forbids is the
        # one to realtime. Naming the opposite path makes the mutation the
        # exact thing the invariant rules out.
        broken["fallback_path"] = "realtime"
    elif case == "mixed_paths":
        broken["realtime"] = copy.deepcopy(broken.get("fast", {}))
    elif case == "drop_block":
        broken.pop("fast", None)
    elif case == "negative_offset":
        broken["media_offset_ms"] = -1
    elif case == "unreviewed_summary":
        broken["approved_by_human"] = False
    elif case == "empty_summary":
        broken["markdown"] = ""
    elif case == "zeroth_revision":
        broken["revision"] = 0
    elif case == "empty_note":
        broken["text"] = ""
    elif case == "unknown_source":
        # A capture route the desktop app could plausibly grow, not a nonsense
        # string: the claim is that the enum is closed against *new* sources
        # until someone decides how much to trust them.
        broken["source"] = "clipboard"
    elif case == "uuid5_note_id":
        # A real UUIDv5, not a malformed string, so the rejection is about the
        # version nibble and not about the value being unparseable.
        broken["note_id"] = str(uuid.uuid5(uuid.NAMESPACE_URL, "aimeetings"))
    else:  # pragma: no cover - guarded by test_every_negative_case_is_implemented
        raise AssertionError(f"unknown mutation {case}")
    return broken


@unittest.skipIf(Draft202012Validator is None, REASON)
class SchemaConformanceTests(unittest.TestCase):
    """The schemas are real draft-2020-12, and a real validator agrees."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.schemas = sorted(SCHEMAS.glob("*.schema.json"))
        cls.fixtures = sorted(FIXTURES.glob("*.json"))
        cls.stems = {p.name[: -len(".schema.json")]: p for p in cls.schemas}

    def test_the_scan_actually_reaches_the_schemas(self):
        """Without this, every check below passes loudest when most broken.

        An empty glob makes each `for` loop below a no-op, and a suite of
        no-ops is green. The failure this guards against is the whole module
        silently testing nothing.
        """
        self.assertGreaterEqual(
            len(self.schemas), 16,
            f"found {len(self.schemas)} schemas under {SCHEMAS}; the loops below "
            "would pass vacuously",
        )
        self.assertGreaterEqual(
            len(self.fixtures), 24,
            f"found {len(self.fixtures)} fixtures under {FIXTURES}; the loops "
            "below would pass vacuously",
        )

    def test_every_schema_is_valid_draft_2020_12(self):
        for schema_path in self.schemas:
            with self.subTest(schema=schema_path.name):
                schema = json.loads(schema_path.read_text(encoding="utf-8"))
                Draft202012Validator.check_schema(schema)

    def test_every_fixture_maps_to_exactly_one_schema(self):
        """A fixture nobody validates is coverage that reports itself as present."""
        for fixture in self.fixtures:
            with self.subTest(fixture=fixture.name):
                self.assertIsNotNone(
                    _schema_for(fixture, self.stems),
                    f"{fixture.name} matches no schema stem, so nothing validates it",
                )

    def test_every_fixture_validates_against_its_schema(self):
        for fixture in self.fixtures:
            schema_path = _schema_for(fixture, self.stems)
            if schema_path is None:
                continue  # reported by test_every_fixture_maps_to_exactly_one_schema
            with self.subTest(fixture=fixture.name, schema=schema_path.name):
                validator = Draft202012Validator(json.loads(schema_path.read_text(encoding="utf-8")))
                document = json.loads(fixture.read_text(encoding="utf-8"))
                # Some fixtures are a sequence of events rather than one event
                # (the caption revision sequence, for instance). Validating the
                # list against an object schema would fail for the wrong
                # reason, and validating nothing would pass for the wrong one.
                documents = document if isinstance(document, list) else [document]
                self.assertTrue(
                    documents,
                    f"{fixture.name} is an empty sequence, so validating it "
                    "asserts nothing",
                )
                for position, item in enumerate(documents):
                    errors = sorted(
                        validator.iter_errors(item), key=lambda e: list(e.path)
                    )
                    self.assertEqual(
                        [], [f"[{position}]{list(e.path)}: {e.message}" for e in errors],
                    )

    def test_every_negative_case_is_implemented(self):
        """A typo in a case name would otherwise skip that case silently."""
        for fixture_name, case, _ in NEGATIVE_CASES:
            with self.subTest(case=case):
                document = json.loads((FIXTURES / fixture_name).read_text(encoding="utf-8"))
                self.assertNotEqual(
                    document, _mutate(document, case),
                    f"mutation {case} left {fixture_name} unchanged, so the "
                    "rejection test below proves nothing",
                )

    def test_the_schemas_themselves_reject_the_negative_cases(self):
        """The invariants are structural, not merely written in a description."""
        for fixture_name, case, reason in NEGATIVE_CASES:
            fixture = FIXTURES / fixture_name
            schema_path = _schema_for(fixture, self.stems)
            with self.subTest(case=case, reason=reason):
                validator = Draft202012Validator(json.loads(schema_path.read_text(encoding="utf-8")))
                broken = _mutate(json.loads(fixture.read_text(encoding="utf-8")), case)
                self.assertTrue(
                    list(validator.iter_errors(broken)),
                    f"{schema_path.name} accepted a document that violates: {reason}",
                )



class ContractClosureTests(unittest.TestCase):
    """Closedness is checkable with the standard library, so it always runs.

    This deliberately sits outside the skipped class above. The invariant it
    pins is the mechanism behind two of that class's negative cases, and gating
    a load-bearing premise behind an optional dependency would mean the default
    suite never checks it.
    """

    @classmethod
    def setUpClass(cls) -> None:
        cls.stems = {
            p.name[: -len(".schema.json")]: p
            for p in sorted(SCHEMAS.glob("*.schema.json"))
        }

    def test_the_scan_actually_reaches_the_schemas(self):
        self.assertGreaterEqual(
            len(self.stems), 16,
            f"found {len(self.stems)} schemas under {SCHEMAS}; the loop below "
            "would pass vacuously",
        )

    def test_the_contracts_are_closed(self):
        """Two negative cases above are rejected only because the schema is closed.

        `add_person_id` and `add_fallback` add a property the schema does not
        declare, and a real validator rejects them under `additionalProperties`
        rather than under any rule naming those fields -- there is no such rule,
        and there does not need to be. That makes closedness the mechanism for
        "no caption carries a person_id" and "no contract has a fallback-shaped
        field", so it is load-bearing rather than stylistic, and opening a
        schema would silently retire both invariants.

        The sidecars are deliberately open: they carry recorder-specific extras
        that this repository does not define. Listing them here means a new open
        schema fails this test and has to be argued for.
        """
        deliberately_open = {"recording-sidecar-v2", "recording-sidecar-v3"}
        for stem, path in sorted(self.stems.items()):
            with self.subTest(schema=stem):
                schema = json.loads(path.read_text(encoding="utf-8"))
                if stem in deliberately_open:
                    self.assertNotEqual(
                        False, schema.get("additionalProperties"),
                        f"{stem} is listed as deliberately open but is closed; "
                        "remove it from the exception list",
                    )
                    continue
                self.assertIs(
                    False, schema.get("additionalProperties"),
                    f"{stem} does not set additionalProperties:false, so an "
                    "undeclared field would be accepted",
                )


def _uuid_fields(schema, marker):
    """Property names whose ``pattern`` is UUID-shaped, at any depth.

    Restricted by *marker* rather than collecting every patterned field: the
    journal also pins hex digests and enum-ish strings, and sweeping those in
    would make the enumeration below a list of unrelated things that happens to
    contain the identifiers.
    """
    found = set()

    def walk(node, key=None):
        if isinstance(node, dict):
            pattern = node.get("pattern")
            if key and isinstance(pattern, str) and marker in pattern:
                found.add(key)
            for k, v in node.items():
                walk(v, k)
        elif isinstance(node, list):
            for v in node:
                walk(v, key)

    walk(schema)
    return found


def _patterns_named(schema, name):
    """Every ``pattern`` belonging to a property called *name*, at any depth."""
    found = []

    def walk(node, key=None):
        if isinstance(node, dict):
            if key == name and isinstance(node.get("pattern"), str):
                found.append(node["pattern"])
            for k, v in node.items():
                walk(v, k)
        elif isinstance(node, list):
            for v in node:
                walk(v, key)

    walk(schema)
    return found


class SharedIdentifierTests(unittest.TestCase):
    """`meeting_id` crosses package boundaries, so its pattern is not local.

    The transcription contracts widened the version nibble to admit UUIDv5 for
    ids derived deterministically from a content hash. The meeting-journal
    contracts did not, and widening them is a decision belonging to that
    package. The consequence is that **the same field name is governed by two
    different patterns**, so an id minted at the wider end is rejected at the
    narrower one -- at runtime, in a writer, not here.

    That consequence was stated only in prose. Prose cannot fail, so this pins
    it: the split is enumerated, and a schema that changes sides or is added
    without choosing one breaks this test rather than the pipeline. It needs no
    third-party package, because a cross-package invariant gated behind an
    optional dependency is not checked by default.
    """

    V5_ADMITTED = "[45]"

    @classmethod
    def setUpClass(cls) -> None:
        cls.by_stem = {}
        for path in sorted(SCHEMAS.glob("*.schema.json")):
            patterns = _patterns_named(json.loads(path.read_text(encoding="utf-8")), "meeting_id")
            if patterns:
                cls.by_stem[path.name[: -len(".schema.json")]] = patterns

    def test_the_scan_actually_finds_meeting_id_patterns(self):
        self.assertGreaterEqual(
            len(self.by_stem), 10,
            f"only {len(self.by_stem)} schemas expose a patterned meeting_id; "
            "the partition below would be drawn over almost nothing",
        )

    def test_every_meeting_id_pattern_is_one_of_exactly_two(self):
        """No third dialect. A typo'd pattern is a silent third one."""
        distinct = {p for ps in self.by_stem.values() for p in ps}
        self.assertEqual(
            2, len(distinct),
            "meeting_id should be governed by exactly two patterns (v4-only "
            f"and v4-or-v5); found {len(distinct)}: {sorted(distinct)}",
        )

    def test_the_split_runs_along_the_package_boundary(self):
        """Which schemas admit v5 is a fact worth failing over when it moves."""
        wide = {s for s, ps in self.by_stem.items() if any(self.V5_ADMITTED in p for p in ps)}
        narrow = set(self.by_stem) - wide
        self.assertEqual(
            {
                "base-snapshot-v1",
                "command-envelope-v1",
                "commit-manifest-v1",
                "meeting-event-v1",
                # These two are journal payloads rather than journal envelopes,
                # but their `meeting_id` has to name a meeting the journal
                # already holds, so they are governed by the journal's pattern.
                # Putting them on the wide side would move the rejection from a
                # validator to a writer at runtime.
                "meeting-summary-v1",
                "quick-note-v1",
            },
            narrow,
            "the v4-only set should be exactly the contracts whose meeting_id "
            "must name a meeting the journal already holds; a schema that "
            "changed sides has to say so here",
        )
        self.assertTrue(wide, "no schema admits v5, so the split is gone")

    def test_only_the_version_nibble_differs(self):
        """The relaxation must not have widened anything else in passing.

        Substituting the version nibble back should make the two patterns
        identical. If it does not, the wider pattern also loosened the variant
        nibble or a length, which is a different and unargued change.
        """
        wide = sorted({p for ps in self.by_stem.values() for p in ps if self.V5_ADMITTED in p})
        narrow = sorted({p for ps in self.by_stem.values() for p in ps if self.V5_ADMITTED not in p})
        self.assertTrue(wide and narrow)
        self.assertEqual(
            set(narrow), {p.replace(self.V5_ADMITTED, "4") for p in wide},
            "the wide pattern differs from the narrow one by more than the "
            "version nibble",
        )

    def test_a_v5_id_is_demonstrably_refused_by_the_journal_contracts(self):
        """Show the breakage rather than asserting it.

        A real uuid5 is built here rather than hand-written, so this cannot
        drift into testing a string that merely looks like one.
        """
        v5 = str(uuid.uuid5(uuid.NAMESPACE_URL, "aimeetings/meeting/example"))
        self.assertEqual("5", v5[14], "constructed value is not actually a v5")
        wide = next(p for ps in self.by_stem.values() for p in ps if self.V5_ADMITTED in p)
        narrow = next(p for ps in self.by_stem.values() for p in ps if self.V5_ADMITTED not in p)
        self.assertRegex(v5, wide)
        self.assertNotRegex(
            v5, narrow,
            "the journal pattern accepts a v5, so the constraint this class "
            "exists to record no longer holds and the prose should be removed",
        )

    def test_a_v4_id_satisfies_both_ends(self):
        """The intersection is non-empty, which is what makes v4 the safe choice."""
        v4 = str(uuid.uuid4())
        for stem, patterns in sorted(self.by_stem.items()):
            for pattern in patterns:
                with self.subTest(schema=stem):
                    self.assertRegex(v4, pattern)


class UncompelledReshapeTests(unittest.TestCase):
    """The journal's reach is per *field*, not per package.

    ``timed_transcript`` reshapes two ids through the same helper, but only one
    of them is compelled to be v4-shaped. ``meeting_id`` reaches the journal, so
    the reshape there buys cross-package acceptance. ``segment_id`` reaches no
    journal schema, so the same reshape there satisfies a rule that does not
    apply: it discards the provenance a v5 nibble would carry and buys nothing.

    That is recorded as a deliberate decision in ``_stable_segment_id`` -- the
    nibble stays inaccurate because ``uuid.uuid5`` mandates SHA-1 while the seed
    is hashed with SHA-256, and the id is a de-duplication key. A comment cannot
    fail, so the two facts it rests on are pinned here: that the journal does
    not name ``segment_id``, and that the contracts would accept a real v5 there
    if the trade were ever judged differently.
    """

    JOURNAL = (
        "base-snapshot-v1",
        "command-envelope-v1",
        "commit-manifest-v1",
        "meeting-event-v1",
    )
    UUID_SHAPED = "[0-9a-f]{8}"

    @classmethod
    def setUpClass(cls) -> None:
        cls.constrained = set()
        for stem in cls.JOURNAL:
            schema = json.loads((SCHEMAS / f"{stem}.schema.json").read_text(encoding="utf-8"))
            cls.constrained |= _uuid_fields(schema, cls.UUID_SHAPED)

    def test_the_scan_actually_finds_constrained_fields(self):
        """A scan that found nothing would make every claim below vacuous."""
        self.assertGreaterEqual(
            len(self.constrained), 5,
            f"only {sorted(self.constrained)} were found; the journal is known "
            "to pin more than that, so the walk is not reaching them",
        )

    def test_the_journal_constrains_exactly_these_fields(self):
        """Enumerated, so a newly-pinned field has to be considered here."""
        self.assertEqual(
            {
                "command_id",
                "event_id",
                "idempotency_key",
                "meeting_id",
                "staging_id",
            },
            self.constrained,
            "the set of journal-constrained identifiers moved; any id the "
            "transcription package reshapes for the journal's benefit has to "
            "be re-checked against this list",
        )

    def test_segment_id_is_not_among_them(self):
        """The load-bearing half: the reshape on `segment_id` is uncompelled."""
        self.assertNotIn(
            "segment_id", self.constrained,
            "the journal now constrains segment_id, so reshaping it to v4 is "
            "compelled after all and _stable_segment_id's comment is wrong",
        )

    def test_the_contracts_would_accept_a_real_v5_segment_id(self):
        """The declined option is still open, and shown to be, not asserted."""
        v5 = str(uuid.uuid5(uuid.NAMESPACE_URL, "aimeetings/segment/example"))
        self.assertEqual("5", v5[14], "constructed value is not actually a v5")
        checked = 0
        for path in sorted(SCHEMAS.glob("*.schema.json")):
            for pattern in _patterns_named(json.loads(path.read_text(encoding="utf-8")), "segment_id"):
                with self.subTest(schema=path.name):
                    self.assertRegex(
                        v5, pattern,
                        "a v5 segment_id is refused, so the choice recorded in "
                        "_stable_segment_id is not actually available",
                    )
                    checked += 1
        self.assertTrue(checked, "no schema patterns segment_id; nothing was checked")
JOURNAL_STEMS = {
    "base-snapshot-v1",
    "command-envelope-v1",
    "commit-manifest-v1",
    "meeting-event-v1",
}

_UUID_SHAPED = "[0-9a-f]{8}"

TRANSCRIPTION_ONLY_IDS = {
    "segment_id",
    "evidence_id",
    "person_id",
    "error_id",
    "context_id",
}


class TranscriptionOnlyIdentifierTests(unittest.TestCase):
    """The v4/v5 split is per *field*, not per package.

    ``SharedIdentifierTests`` pins the one field that genuinely crosses:
    ``meeting_id`` is named by both packages, so the narrower journal pattern
    governs it and a deterministic id has to be reshaped into v4 form to
    survive both ends.

    Every other identifier in the transcription contracts is named by no
    journal schema at all. Nothing constrains those to v4, so a producer that
    reshapes them is paying the cost this relaxation exists to remove --
    provenance destroyed on the version nibble -- to satisfy a rule that does
    not apply to them. That distinction lived only in the reasoning behind the
    relaxation, so it is pinned here: if the journal ever names one of these
    fields, the field stops being free and this fails rather than the day some
    writer is rejected.
    """

    @classmethod
    def setUpClass(cls) -> None:
        cls.journal = {
            stem: json.loads((SCHEMAS / f"{stem}.schema.json").read_text(encoding="utf-8"))
            for stem in sorted(JOURNAL_STEMS)
        }

    def test_the_journal_constrains_exactly_these_identifier_fields(self):
        """An enumerated list, so a newly-constrained field cannot arrive quietly.

        Only UUID-shaped patterns count. The journal also pins hashes and event
        types, but those are not identity fields and are governed by neither
        end of the v4/v5 split.
        """
        constrained = set()
        for schema in self.journal.values():
            for name in _property_names(schema):
                patterns = _patterns_named(schema, name)
                if patterns and all(_UUID_SHAPED in p for p in patterns):
                    constrained.add(name)
        self.assertEqual(
            {"meeting_id", "event_id", "idempotency_key", "command_id", "staging_id"},
            constrained,
            "the set of identifier fields the journal pins to a UUID pattern "
            "has changed; the free/constrained split below has to be redrawn",
        )

    def test_transcription_only_identifiers_are_named_by_no_journal_schema(self):
        for field in sorted(TRANSCRIPTION_ONLY_IDS):
            for stem, schema in self.journal.items():
                with self.subTest(field=field, schema=stem):
                    self.assertEqual(
                        [], _patterns_named(schema, field),
                        f"{stem} now constrains {field}, so it is no longer "
                        "free to carry a deterministic v5",
                    )

    def test_a_real_v5_is_accepted_for_a_transcription_only_identifier(self):
        """Built, not hand-written, so it cannot drift into a lookalike string."""
        v5 = str(uuid.uuid5(uuid.NAMESPACE_URL, "aimeetings/segment/example"))
        self.assertEqual("5", v5[14], "constructed value is not actually a v5")
        schema = json.loads((SCHEMAS / "final-transcript-segment-v1.schema.json").read_text(encoding="utf-8"))
        patterns = _patterns_named(schema, "segment_id")
        self.assertTrue(patterns, "segment_id is no longer patterned at all")
        for pattern in patterns:
            self.assertRegex(
                v5, pattern,
                "a deterministic segment_id is refused by the very contract "
                "that widened to admit it",
            )

    def test_the_journal_payload_is_open_which_is_why_the_claim_is_narrow(self):
        """Records *why* the claim is "constrains", not "never reaches".

        ``payload`` declares no properties and does not close, so an id nested
        inside one is governed by no pattern at either end. That is what makes
        "no journal schema constrains ``segment_id``" the accurate statement
        and "``segment_id`` never reaches the journal" an overclaim -- the
        latter is about code paths and is not checked anywhere.

        If a payload is ever closed or given declared properties, that
        reasoning stops holding and this fails, rather than the README quietly
        becoming wrong.
        """
        open_payloads = [
            stem
            for stem, schema in self.journal.items()
            if isinstance(schema.get("properties", {}).get("payload"), dict)
            and schema["properties"]["payload"].get("additionalProperties") is not False
            and not schema["properties"]["payload"].get("properties")
        ]
        self.assertEqual(
            ["command-envelope-v1", "meeting-event-v1"], sorted(open_payloads),
            "the set of open journal payloads changed; a closed payload would "
            "start constraining nested identifiers",
        )


def _property_names(schema):
    """Every declared property name, at any depth."""
    names = set()

    def walk(node):
        if isinstance(node, dict):
            props = node.get("properties")
            if isinstance(props, dict):
                names.update(props)
            for value in node.values():
                walk(value)
        elif isinstance(node, list):
            for value in node:
                walk(value)

    walk(schema)
    return names


if __name__ == "__main__":
    unittest.main()
