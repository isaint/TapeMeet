"""Make the fast transcription path report its own health.

`transcription-metrics-v1` and `transcription-error-v1` describe both paths,
but only the realtime path — implemented on macOS — ever produced them. The
Python fast path had no producer at all: a job that failed left a row in the
queue's SQLite database and a line on stderr, and neither of those reaches the
meeting the failure happened to. An operator asking "why were the minutes for
Tuesday's meeting late" had nothing in the journal to answer with.

This module is the fast path's half of that contract. It deliberately mirrors
nothing from the realtime side: the schema forbids carrying both blocks in one
report precisely so path health can never be averaged together and then used to
justify a silent cross-path fallback, and nothing here can express the other
path's numbers even by accident.

**The reporting window is exactly one job attempt.** That is not a simplifying
choice, it is forced: every report must name a `meeting_id`, and a window
spanning several jobs would span several meetings, so any wider window would
have to attribute one meeting's numbers to another meeting's id.

Nothing here may fail a job. The user's transcript is the job's result; a
health report about it is an extra destination, exactly as the transcript
ingest is.
"""

from __future__ import annotations

import contextvars
import hashlib
import sys
import time
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterator

from .meeting_journal import JournalError, MeetingJournal
from .provider_capabilities import RUNTIME_PROVIDER_IDS
from .timed_transcript import stable_uuid4

__all__ = [
    "FastPathTally",
    "METRICS_EVENT_TYPE",
    "ERROR_EVENT_TYPE",
    "contract_provider_id",
    "error_code_for",
    "fast_path_window",
    "note_http_status",
    "record_fast_attempt",
]

METRICS_EVENT_TYPE = "transcription_metrics"
ERROR_EVENT_TYPE = "transcription_error"

FAST_PATH = "fast"


@dataclass
class FastPathTally:
    """The throttling and service failures one job attempt ran into.

    Counted at the HTTP layer rather than at the provider boundary because a
    long recording is uploaded window by window: a job that survives three
    429s by splitting and re-sending has genuinely been throttled three times,
    and a per-job boolean would report it as one.
    """

    retry_429: int = 0
    retry_5xx: int = 0
    started_at: float = field(default_factory=time.monotonic)

    def elapsed_ms(self) -> int:
        return max(0, int((time.monotonic() - self.started_at) * 1000))


_ACTIVE: contextvars.ContextVar[FastPathTally | None] = contextvars.ContextVar(
    "aimeetings_fast_path_tally", default=None
)


@contextmanager
def fast_path_window() -> Iterator[FastPathTally]:
    """Count HTTP failures for the duration of one fast transcription attempt.

    A context variable rather than a threaded-through argument: the counters
    are written at `classify_http`, six frames below `process_job`, and the
    path between them is the provider interface that third-party providers
    also implement. Widening that interface to carry a metrics object would
    make observability a requirement of writing a provider.

    The variable is set inside the worker thread that runs the job, so two
    jobs running concurrently cannot see each other's counters.
    """
    tally = FastPathTally()
    token = _ACTIVE.set(tally)
    try:
        yield tally
    finally:
        _ACTIVE.reset(token)


def note_http_status(status: int) -> None:
    """Record one throttled or failed provider response, if anyone is counting.

    Called unconditionally from the HTTP error funnel. Outside a job — a
    control-API request, a token mint during a realtime handshake — there is no
    active window and this is a no-op, which is what keeps the realtime path's
    numbers out of a fast report.
    """
    tally = _ACTIVE.get()
    if tally is None:
        return
    if status == 429:
        tally.retry_429 += 1
    elif 500 <= status <= 599:
        tally.retry_5xx += 1


def contract_provider_id(provider_name: object) -> str | None:
    """The contract's name for a runtime provider, or ``None`` if it has none.

    A self-hosted LiteLLM gateway is not one of the three Azure providers the
    contract enumerates, and there is no honest way to file its health under
    one of their names. Reporting nothing is correct: the alternative is a
    dashboard that blames Azure for a gateway the maker runs themselves.
    """
    if not isinstance(provider_name, str):
        return None
    return RUNTIME_PROVIDER_IDS.get(provider_name)


def error_code_for(exc: BaseException) -> str:
    """Map a runtime failure onto the contract's provider-neutral classes.

    Attribution is carried on the exception by whoever raised it, never
    recovered by matching on the message text — a message is written for a
    human and gets rewritten, and a classifier that reads one silently starts
    returning `internal` the day somebody improves the wording.

    `internal` therefore means "this build could not attribute the failure",
    which is a true statement about the runtime and is more useful than a
    plausible guess an operator would act on.
    """
    code = getattr(exc, "contract_code", None)
    if isinstance(code, str) and code:
        return code
    return "internal"


def _key(*parts: object) -> str:
    seed = "aimeetings/fast-observability/" + "/".join(str(part) for part in parts)
    return stable_uuid4(hashlib.sha256(seed.encode("utf-8")).digest())


def _metrics_payload(meeting_id: str, provider_id: str, *, tally: FastPathTally,
                     failed: bool, started_at: str, ended_at: str) -> dict[str, Any]:
    return {
        "version": 1,
        "meeting_id": meeting_id,
        "provider_id": provider_id,
        "path": FAST_PATH,
        "window_started_at": started_at,
        "window_ended_at": ended_at,
        "fast": {
            "transcription_duration_ms": tally.elapsed_ms(),
            # One attempt is the whole window, so the fraction is 0 or 1. A
            # dashboard averaging these across a day gets the real rate; a
            # single report claiming "0.5 of this job failed" would not.
            "failure_rate": 1.0 if failed else 0.0,
            "retry_count_429": tally.retry_429,
            "retry_count_5xx": tally.retry_5xx,
        },
    }


def _error_payload(meeting_id: str, provider_id: str, *, exc: BaseException,
                   error_id: str, occurred_at: str) -> dict[str, Any]:
    return {
        "version": 1,
        "meeting_id": meeting_id,
        "error_id": error_id,
        "code": error_code_for(exc),
        # The classification the queue itself acts on, so the journal and the
        # retry decision can never disagree about whether this was worth
        # another attempt. It authorises a retry on the fast path only.
        "retryable": bool(getattr(exc, "retryable", True)),
        "provider_id": provider_id,
        "path": FAST_PATH,
        "message": f"{type(exc).__name__}: {exc}"[:1000],
        "occurred_at": occurred_at,
    }


def record_fast_attempt(
    state_dir: Path | str,
    meeting_id: str | None,
    provider_name: object,
    *,
    tally: FastPathTally,
    attempt: int,
    started_at: str,
    ended_at: str,
    error: BaseException | None = None,
) -> list[str]:
    """Append this attempt's health to the meeting's journal.

    Returns the event types that landed, so a caller — in practice a test — can
    tell "reported nothing" apart from "reported and it was a duplicate".

    Reports nothing, silently, when the recording was not made for a live
    meeting or the provider has no contract identity. Both are ordinary: an
    imported file has no journal to file health against, and inventing one
    would mint a meeting folder out of a recording nobody held a meeting for.
    """
    if not meeting_id:
        return []
    provider_id = contract_provider_id(provider_name)
    if provider_id is None:
        return []
    try:
        journal = MeetingJournal(state_dir, meeting_id)
        if not journal.meeting_root.is_dir():
            return []
    except (JournalError, OSError) as exc:
        print(
            f"cannot open meeting journal {meeting_id} for fast-path metrics: {exc}",
            file=sys.stderr,
        )
        return []

    events: list[tuple[str, dict[str, Any]]] = [(
        METRICS_EVENT_TYPE,
        _metrics_payload(
            meeting_id, provider_id, tally=tally, failed=error is not None,
            started_at=started_at, ended_at=ended_at,
        ),
    )]
    if error is not None:
        events.append((
            ERROR_EVENT_TYPE,
            _error_payload(
                meeting_id, provider_id, exc=error,
                # Derived, not random: an operator replaying a job must not
                # accumulate a new copy of the same failure on every replay.
                error_id=_key("error", meeting_id, attempt),
                occurred_at=ended_at,
            ),
        ))

    landed: list[str] = []
    for event_type, payload in events:
        envelope = {
            "version": 1,
            "meeting_id": meeting_id,
            "command_id": _key("command", event_type, meeting_id, attempt),
            # Keyed by attempt, so attempt 2's success is not swallowed as a
            # duplicate of attempt 1's failure.
            "idempotency_key": _key(event_type, meeting_id, attempt),
            "event_type": event_type,
            "payload": payload,
            # No CAS: captions and notes are appended to this same journal
            # while a transcription job runs.
            "expected_seq": None,
        }
        try:
            result = journal.append_command(envelope)
        except (JournalError, OSError) as exc:
            print(
                f"could not record {event_type} for meeting {meeting_id}: {exc}",
                file=sys.stderr,
            )
            return landed
        if result["status"] == "appended":
            landed.append(event_type)
    return landed
