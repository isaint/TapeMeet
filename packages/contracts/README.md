# Cross-platform contracts

This package is the executable source of truth for data exchanged between
AIMeetings platform apps and `packages/transcription-runtime`. It contains data
contracts only; platform capture and UI code remain native.

## RecordingSidecar v2 and v3

`schemas/recording-sidecar-v2.schema.json` describes the shared baseline for
`<stamp>_meta.json` files. macOS emits v3, defined by
`schemas/recording-sidecar-v3.schema.json`, when using its current recorder.
All producers emit `version`, `title`, `appName`, `startedAt`, `stoppedAt`,
`participants`, `micDelaySeconds`, and `files`. `noteRelativePath` is optional
for compatibility with macOS sidecars that omit a nil optional; when present it
may be a safe vault-relative POSIX path or `null`.

V3 adds optional structured `calendarEvent` metadata: the matched event's
identifier, title, scheduled times, and participants. Attendee email addresses
remain only in the owner-readable sidecar; published notes expose names and
schedule metadata but not addresses. Consumers must continue accepting v2.

Nullability is intentional:

- `title` and `appName` are required but nullable because Android can record
  without meeting context. macOS and Windows currently always emit strings.
- `files.mix` is required but nullable because Android preserves usable raw
  `app`/`mic` tracks when final mix creation fails. At least one file role must
  be non-null. macOS and Windows always emit a non-null mix.
- `files.app` and `files.mic` are optional and nullable. macOS omits unavailable
  optional tracks; Windows and Android serialize them as `null`.
- `noteRelativePath` is optional and nullable. Consumers normalize accepted
  values to forward-slash vault-relative paths.

Unknown top-level properties are allowed so a platform can add diagnostic
provenance without changing v2 semantics. Android currently adds `capture`
(`farEndMode`, source/sample-rate details, escalation state, and device data).
Unknown `files` roles are rejected because consumers use that object to select
and retain audio.

### Producers and consumers

| Platform | Produces | Consumes | Current difference |
| --- | --- | --- | --- |
| macOS (`apps/macos`) | Yes (v3) | Yes | Non-null title/app/mix; omits nil optionals; may add calendar context |
| Windows (`apps/windows`) | Yes | Tests/queue consume | Non-null title/app/mix; writes explicit null optionals |
| Android (`apps/android`) | Yes | Yes, on-device pipeline | Nullable context/mix; adds `capture` extension |
| Shared runtime (`packages/transcription-runtime`) | No | Yes | Normalizes `noteRelativePath`; selects audio by role |

Fixtures capture a complete desktop recording and Android's real raw-track
recovery shape. The contract documents existing differences; it does not force
business-model changes into any platform.

## Meeting journal core v1 contracts

`schemas/meeting-event-v1.schema.json`, `command-envelope-v1.schema.json`,
`base-snapshot-v1.schema.json`, and `commit-manifest-v1.schema.json` define the
local runtime journal slice:

- `MeetingEvent v1`: append-only record with `prev_hash` / `record_hash` chain.
- `CommandEnvelope v1`: API-facing append command payload with idempotency and
  `expected_seq` CAS.
- `BaseSnapshot v1`: staged cutoff payload built from validated events.
- `CommitManifest v1`: atomic `commit.json` marker with `commit_revision` and
  `head_hash` for deterministic rebuild ordering and fork detection.

Fixtures under `fixtures/*-v1-*.json` provide executable examples, including a
canonical hash fixture for deterministic UTF-8 sorted-key compact JSON hashing.

## Transcription v1 contracts

`schemas/caption-channel-v1.schema.json`,
`schemas/live-caption-event-v1.schema.json`,
`schemas/final-transcript-segment-v1.schema.json`,
`schemas/speaker-identity-evidence-v1.schema.json`,
`schemas/provider-capabilities-v1.schema.json`,
`schemas/transcription-error-v1.schema.json`,
`schemas/meeting-context-event-v1.schema.json`, and
`schemas/transcription-metrics-v1.schema.json` define the provider-neutral
transcription slice. They describe data shapes only; no provider call lives in
this package.

- `CaptionChannel v1`: stable `channel_id` tokens (`mic`, `app`) for the side
  of the meeting that produced caption audio. These are never localized display
  labels; each client resolves human-readable text locally.
- `LiveCaptionEvent v1`: in-meeting realtime caption. A stable `segment_id`
  plus a monotonic `revision` lets a partial be superseded by a later partial
  and finally by the `is_final` revision of that segment. Producers that know
  the capture source carry the optional `channel_id` token from
  `CaptionChannel v1`.
- `FinalTranscriptSegment v1`: post-meeting Azure Speech Fast Transcription
  segment, the transcript of record, with `start_ms`/`end_ms` and optional
  `confidence`.
- `SpeakerIdentityEvidence v1`: an accumulating claim linking a `speaker_tag`
  to a `person_id`, with `method`, `confidence`, and `confirmed_by_human`.
- `ProviderCapabilities v1`: what a provider can actually do, so no caller
  infers a capability from a provider name.
- `TranscriptionError v1`: provider-neutral failure with the originating
  `path`, a `retryable` flag, and optional `retry_after_ms`.
- `MeetingContextEvent v1`: user or meeting context anchored to the media
  timeline by `media_offset_ms`.
- `TranscriptionMetrics v1`: the operational fields the runtime must report,
  made contractual rather than ad-hoc logging. The macOS client produces the
  realtime reports; `transcription_queue.observability` produces the fast ones,
  where the reporting window is exactly one job attempt — a wider window would
  have to attribute one meeting's numbers to another meeting's `meeting_id`.

Every contract pins `version` to 1, carries `meeting_id` as a UUIDv4, uses
RFC3339 timestamps with a UTC offset, and expresses `media_offset_ms`,
`start_ms` and `end_ms` as non-negative integer milliseconds, matching the
meeting-journal conventions above.

### Invariants the schemas enforce

Realtime and fast are fully decoupled. Each carries its own source, its own
error and its own metrics block, and no schema has a field that could express a
fallback from one path to the other: a realtime failure must never silently
fall back to the fast path, or the reverse. Recovery is an explicit caller
decision, surfaced to the user.

Realtime output is temporary. `LiveCaptionEvent.authority` is pinned to
`provisional` and `FinalTranscriptSegment.authority` to `authoritative`, so
caption text can never be persisted as the transcript of record.

Caption channels are source identity, not UI copy. The only v1 tokens are
`mic` for microphone audio and `app` for conferencing-app audio. Persisting or
sending `Me`, `Meeting`, `我`, `对方`, or any other display label would couple
the data model to one locale and recreate the platform drift this repository is
designed to prevent.

`speaker_tag` is a session-local Azure diarization tag only, never a
cross-meeting identity. Caption and transcript segments have no `person_id`
field at all; mapping a tag to a person requires `SpeakerIdentityEvidence`, and
`method: diarization` can never set `confirmed_by_human` to true.

A segment's `end_ms` may not exceed the media duration its own `provider_id`
declares it accepts. The bound is read from the capability fixtures, so raising
a provider's declared limit relaxes it automatically. This is deliberately a
bound on *magnitude*, not on correctness: these contracts name no provider's
wire field, so they cannot check that an adapter read the right key. What they
can catch is a unit mistake — Azure reports durations in 100ns ticks as well as
milliseconds, and reading ticks as milliseconds inflates every offset by
10000x, which puts any phrase longer than 0.72s past the `azure_speech` limit.
Shorter phrases still pass, so this narrows the window rather than closing it;
only a captured live response verifies the key names themselves.

`azure_speech`, `azure_openai_audio` and `azure_openai_realtime` are distinct
`provider_id`s with distinct capabilities and are never conflated. The Azure
Fast Transcription limits are seeded conservatively at 7200 seconds and
262144000 bytes with `limits_verified: false`; these are unverified production
limits and must be measured against the live service before being raised.

`TranscriptionMetrics` reports first-token latency, final latency, reconnect
attempts and successes, and dropped-frame rate for the realtime path, and
transcription duration, failure rate, and 429/5xx retry counts for the fast
path. A report carries exactly one path's block, so path health cannot be
averaged across paths.

Fixtures under `fixtures/*-v1-*.json` provide executable examples, including a
three-revision caption sequence for one `segment_id`, confirmed and unconfirmed
identity evidence, capabilities for all three providers, and a realtime and a
fast metrics window.

### Who produces and consumes these

`FinalTranscriptSegment v1` has a producer and a consumer:

- **Producer**: `transcription_queue.timed_transcript.final_transcript_segments`,
  published by `process_job` as a `<stem>.segments.json` sidecar next to
  `<stem>.transcript.md`. It emits only when the provider is `azure_speech` —
  the only provider that calls the fast transcription endpoint the `source`
  const names — and only for segments that actually carry timing. A response
  with no usable offsets produces no sidecar, because an all-zero sidecar reads
  as real data. `packages/transcription-runtime/tests/test_timed_transcript.py`
  validates the emitted objects with this package's own validator rather than
  restating the contract.
- **Consumer**: the macOS library's timed transcript panel
  (`Sources/TimedTranscript.swift`), which refuses any object that is not
  `authoritative` and not the fast source.

`CaptionChannel v1` is implemented by the macOS and Windows live-caption
surfaces today: both exchange `mic`/`app` as source identity and resolve display
labels locally.

`LiveCaptionEvent v1` has a macOS producer, and on Windows it has
`AIMeetings.Captions.LiveCaptionEventBuilder` — which turns the client's
internal `CaptionEvent` stream into contract events by giving it the identity it
never had. Azure reports a growing hypothesis and then a phrase and says nothing
about which hypotheses belong to which phrase; the overlay never needed to know,
because it replaced whatever was on screen. A journal does, since a partial that
cannot be superseded is appended instead, and the meeting ends with every
half-formed guess preserved beside the sentence that replaced it. The builder
holds one open segment per channel — microphone and meeting audio are two people
talking at once — and pins `authority` to `provisional`.

It is **not yet wired into the Windows tray app**, which has no meeting journal
of its own to file events against: the app project is WinForms and cannot be
built or tested outside Windows, so wiring it here would ship untested. The
builder is fully covered by `AIMeetings.Captions.Tests`, which does run
anywhere.

`TranscriptionMetrics v1` and `TranscriptionError v1` have producers on both
paths: the macOS realtime session, and `transcription_queue.observability` for
the fast path. The remaining v1 contracts in this package still have neither a
producer nor a consumer. They are agreed shapes, not shipped behaviour.

## Provider-neutral lifecycle reference

`reference-v1/` preserves the provider-neutral lane model used by
`transcription_queue.transcription_runtime` and the strict Swift/.NET reference
adapters. It is deliberately separate from the active product wire schemas
above: the reference model exercises independent Realtime/Fast lifecycle
state, lane-scoped extensible provider IDs, bounded retry and queue policy, and
Fast-session provenance without redefining the product's v1 payloads.

Its schemas, fixtures, semantic checks, and native round-trip tests remain
executable. New product producers and consumers must use the top-level
`schemas/` and `fixtures/`; `reference-v1/` is a policy/reference surface, not
a second product wire format.

## Identifier provenance: v4 or v5

Identifiers in these contracts are UUIDs whose **version nibble is meaningful**:
v4 for a randomly minted id, v5 for one derived deterministically from a stable
name. The pattern admits exactly those two and still refuses v1 and v3.

The original pattern pinned the nibble to 4. That was inherited from the
meeting-journal convention rather than chosen as a security property, and the
first real producer showed what it cost. The transcription queue has no UUID for
a job — it is keyed by the sha256 of its audio — and a rerun must republish
*identical* ids, or downstream cannot reconcile two runs of the same recording.
`uuid5` is precisely the name-derived UUID for that job, and a v4-only pattern
rejected it, leaving the producer to rewrite the digest's version and variant
nibbles into v4 shape. That works, but it makes a reproducible hash-derived id
indistinguishable from a random one, and misinforms anything that later reads
the version.

So the pattern was widened rather than worked around. A deterministic source can
now say `uuid5` and be believed; a random source keeps using `uuid4`. Ids already
reshaped into v4 remain valid — this is a relaxation, never a tightening.

One constraint does not follow from this, and it is narrower than it first
appears. `meeting_id` is shared with the meeting-journal contracts, and **those
still admit v4 only**. A meeting id that must also appear in a journal event
therefore has to be v4 until the journal makes the same change; that is a
cross-package decision belonging to the journal, not something these schemas
should widen unilaterally. `SharedIdentifierTests` enumerates that split so a
schema changing sides fails a test rather than a writer.

The split runs along **fields, not packages**. `meeting_id` is the only
identifier both packages name. The journal pins exactly five UUID-shaped fields
— `meeting_id`, `event_id`, `idempotency_key`, `command_id`, `staging_id` — and
`segment_id`, `evidence_id`, `person_id`, `error_id` and `context_id` are not
among them. Those five are named by no journal schema, so nothing constrains
them to v4 and a producer deriving them from a hash can say `uuid5` today. A
producer that reshapes *those* into v4 form is paying this relaxation's cost —
provenance destroyed on the version nibble — to satisfy a rule that does not
apply to them.

The accurate claim is that the journal *constrains* no transcription-only
identifier, not that such an identifier never reaches the journal. A journal
`payload` declares no properties and does not close, so an id nested inside one
is governed by no pattern at either end. `TranscriptionOnlyIdentifierTests`
pins both halves, including the open payload that makes the narrow wording the
correct one; if a payload is ever closed, that reasoning stops holding and the
test fails rather than this paragraph quietly going stale.

Deriving a `meeting_id` from a content hash is safe here because the id and the
audio it is derived from live in the same local vault: anyone who can read the
id can already read the recording, so determinism leaks nothing that was
otherwise withheld. If that ever stops being true, the fix is unpredictable ids
plus a persistent mapping table, not a version nibble.

### `meeting_id` is a denotation, not just a shape

Everything above is about the *shape* of a `meeting_id`. Shape is the smaller
half of the problem. Two production sites mint one, and they name different
things: the journal mints a random id per meeting, while the transcription queue
derives one from the recording's content hash, because a queue job has no meeting
to point at. Both produce values matching every pattern in this repository.

So a record can be fully valid and still carry a `meeting_id` that resolves to no
meeting. **Validation cannot detect this** — the two identity spaces are
indistinguishable by shape, which is asserted directly rather than described. The
schema layer has no way to express which meeting an id denotes, so the only
mechanism available is telling the producer, in the field description: carry
through the id of the meeting the record actually describes, never mint one to
satisfy the pattern.

That makes the earlier advice a trap worth naming. Reshaping a derived id into v4
form so it "can also appear in the journal" satisfies the journal's *pattern*
while leaving the id in the queue's identity space — a well-formed id naming
nothing. An id that must resolve in the journal has to be v4 **and** originate
there.

`IdentitySpaceTests` pins this, and its weakness is deliberate: it checks that
the telling exists, not that any producer obeys it. It cannot make the invariant
safe, only make its deletion loud. Reconciling the two spaces is a decision for
the queue and the journal, and is open.

## Versioning and compatibility

A version identifies field meaning, not an app release. Additive optional
metadata may remain in v2 because consumers must ignore unknown top-level
fields. Removing a field, making an optional/nullable value mandatory, changing
a field's meaning or units, or changing path semantics requires a new version
and schema. Producers should write one version; consumers may read supported
older versions and must reject unknown versions rather than guess.

Run the dependency-free validation suite from the repository root:

```bash
python3 -m unittest discover -s packages/contracts/tests -v
```

## Checking that the guards still carry information

The validators in the test suite enforce invariants the schemas cannot express —
JSON Schema draft-2020-12 has no way to say `end_ms >= start_ms`, and no way to
say a `speaker_tag` must not be a person's identifier. Those checks are only
worth having if something would notice their absence.

```bash
python3 packages/contracts/tools/guard_inertness_sweep.py
```

The sweep severs each `raise AssertionError` in turn, re-runs the suite in a
temporary copy of this package, and reports which guards nobody misses. A guard
that can be removed with the suite still green is *inert*: written, reached, and
carrying no information, because no input ever reaches its failing branch. That
is not missing coverage — nothing is absent — so it cannot be found by looking
for untested lines.

Run it after adding or changing a guard rather than once. A new input written for
a new check can trip that check before reaching an older one behind it, pushing a
neighbouring guard into inertness that was previously live.

Fixing an inert guard means adding an **input**, not another assertion. An
assertion describes the input you already chose; only a new input widens the
space. Where possible the input should come from outside this package — the two
defects the sweep found in the transcription contracts were both cases where the
fixtures and the schema had the same author and therefore agreed with each other.

At the time the sweep landed it scored 23 of 43 guards inert — more than half of
what these validators claim to check, they did not check. All 43 are live now,
and the sweep is the regression test for that: `InertGuardTests` supplies the
inputs the fixtures never contained. The families were telling. Every validator's
"must be an object" entry check was inert, because a fixture is always an object;
so was `meeting_id mismatch` on four of the six shapes that accept an expected id,
which meant a caller passing provenance was making a decorative assertion. So were
the type helpers, because a hand-written fixture never has `is_final: 1` or a
confidence of `87` — the two mistakes a real producer is most likely to make.

### Sweeping something other than this package

The sweep takes a target, because the shape it looks for is not specific to
these contracts:

```bash
python3 packages/contracts/tools/guard_inertness_sweep.py contracts
python3 packages/contracts/tools/guard_inertness_sweep.py meeting-journal
```

A target names what to copy, what to mutate, which suite classifies a guard, and
an optional broader suite used to confirm the one verdict a narrow suite can get
wrong. **Live needs no confirmation** — a reproducible failure is a failure —
but `inert` from a narrow suite only means *this module's own tests* do not pin
the guard, which is a different claim. On `meeting-journal`, escalating to the
full runtime suite moved **6 of 15** live guards out of the inert pile; every one
of them is pinned by `test_control_api.py` and by nothing in the journal's own
tests. Without escalation the sweep would have reported 56 inert instead of 50
and named six tested guards as untested.

Two further properties, both added because they were violated in practice:

- A red run is re-run before it counts. The target module may be flaky, and a
  flake scored `live` is the instrument reporting someone else's failure as this
  guard's coverage. Anything red-then-green is reported as `unattributable`.
- A refused baseline prints its evidence. The usual cause is environmental, not
  a real failure: copying only one package broke the runtime suite, because one
  test imports across packages and the hygiene scan walks the whole tree. That
  scan's own vacuity guard is what caught it, by failing on 0 scanned files.

## Validating the schemas as schemas

Every other test here reads the schema files with hand-rolled validators. Those
answer "does this JSON say what I think it says"; they cannot answer "is this
valid draft-2020-12, and would a real implementation agree with these fixtures".
A hand-rolled reader is equally happy with an `if/then` that a real validator
never applies.

`tests/test_schema_conformance.py` closes that gap. It checks every schema with
`Draft202012Validator.check_schema`, validates every fixture against the schema
its name selects, and requires the schemas themselves to reject nine documents
that each break one stated invariant. `jsonschema` is deliberately **not** a
dependency — these contracts must be readable with the standard library alone —
so the module skips when it is absent and says how to install it. A skip reports
itself in the run summary as `skipped=N`; a check that simply is not there does
not.

```bash
python3 -m pip install jsonschema
python3 -m unittest discover -s packages/contracts/tests
```

Note *what* rejects those nine. Seven fail on a named keyword (`const`,
`required`, `minimum`, `not`), but a `person_id` on a caption and a
`fallback_path` on an error are rejected **only** by `additionalProperties`.
No rule names those two fields and none needs to — which makes closedness the
mechanism behind "no caption carries a person_id" and "no contract has a
fallback-shaped field", rather than a matter of house style. Opening a schema
would retire both invariants silently. That premise is pinned separately by
`ContractClosureTests`, which needs no third-party package and therefore always
runs, and which names the two deliberately open sidecar schemas so a new open
schema has to be argued for rather than merely added.

This check previously existed only as a sentence in a pull request describing a
virtualenv that had since been deleted. Writing it down found two things that
one-off run had missed: the caption revision fixture is a sequence rather than a
single document, so it had been validated as a list against an object schema and
the mismatch went unnoticed; and the closedness result above, which the prose
version had no way to observe.
