"""Regressions found by audit, each reproduced before it was fixed.

Every test here starts by asserting the fixture really exercised the path -- an
event really was appended, a clock really was parsed, an exception really was
raised -- and only then asserts the corrected behaviour. All four failed against
the tree that shipped them; the failure is recorded in the commit message so a
future reader can tell these apart from tests written after the fact against
code that already worked.
"""

from __future__ import annotations

import shutil
import unittest
import uuid
from pathlib import Path

from transcription_queue.core import OBSIDIAN_TARGET as _OBSIDIAN
from transcription_queue import (
    note_targets,
    quick_note_ingest,
    summary_ingest,
    vault_materializer,
)

SCRATCH = Path(__file__).resolve().parent / ".test-scratch" / "audit-fixes"


def _obsidian_target():
    return _OBSIDIAN


def _request(**overrides) -> dict:
    body = {
        "version": 1,
        "note_id": str(uuid.uuid4()),
        "text": "记得复核报价单",
        "captured_at": "2026-09-01T23:30:00Z",
        "source": "hotkey",
    }
    body.update(overrides)
    return body


class CaptureOffsetTests(unittest.TestCase):
    """Issue 1: `captured_at` must carry the client's local UTC offset.

    Swift's `.iso8601` encoding strategy serialises to GMT, so every capture
    arrived as `...Z`. The runtime files by the zone the timestamp declares --
    which is correct and stays -- so a normalised instant puts a UTC+8 user's
    07:30 note on yesterday's page and prints 23:30 beside it.

    The adjudication (docs/WORKSTREAM_CONTRACT.md § 二) is that the client sends
    the offset rather than the protocol carrying a second field: the expressive
    power is identical, and one fact with two representations is exactly the
    drift this repository keeps paying for.
    """

    LOCAL = "2026-09-02T07:30:00+08:00"
    # The same instant, normalised. This is what the buggy client sent.
    NORMALISED = "2026-09-01T23:30:00Z"

    def test_local_offset_files_and_renders_in_the_user_s_zone(self) -> None:
        request = quick_note_ingest.validate_request(
            _request(captured_at=self.LOCAL))
        self.assertEqual(request["captured_at"], self.LOCAL,
                         "the timestamp must be stored verbatim")
        self.assertEqual(quick_note_ingest.capture_day(self.LOCAL), "2026-09-02")
        self.assertEqual(vault_materializer._capture_clock(self.LOCAL), "07:30")

    def test_the_two_representations_are_distinguishable(self) -> None:
        """The falsifiable half: same instant, different filing.

        Asserting only the happy path would pass against a build that ignored
        the offset entirely. This asserts the *difference*, which is the thing
        the client bug erased.
        """
        self.assertEqual(
            quick_note_ingest._parse_time(self.LOCAL),
            quick_note_ingest._parse_time(self.NORMALISED),
            "the fixture must be the same instant, or this proves nothing")
        self.assertNotEqual(quick_note_ingest.capture_day(self.LOCAL),
                            quick_note_ingest.capture_day(self.NORMALISED))
        self.assertEqual(quick_note_ingest.capture_day(self.NORMALISED),
                         "2026-09-01")
        self.assertNotEqual(vault_materializer._capture_clock(self.LOCAL),
                            vault_materializer._capture_clock(self.NORMALISED))
        self.assertEqual(vault_materializer._capture_clock(self.NORMALISED),
                         "23:30")

    def test_a_timestamp_without_an_offset_is_refused(self) -> None:
        for bare in ("2026-09-02T07:30:00", "2026-09-02 07:30:00", "2026-09-02"):
            with self.assertRaises(quick_note_ingest.QuickNoteError,
                                   msg=f"accepted {bare!r}") as caught:
                quick_note_ingest.validate_request(_request(captured_at=bare))
            self.assertEqual(caught.exception.code, "invalid_captured_at")
            # The renderer has to refuse the same shapes, or a value rejected at
            # the door could still reach a note through some other producer.
            self.assertEqual(vault_materializer._capture_clock(bare), "")

    def test_the_clock_is_not_a_fixed_column_slice(self) -> None:
        """RFC3339 spellings the old `value[11:16]` slice got wrong.

        A lowercase `t` and fractional seconds are both legal and both used to
        misalign, which produced a clock that was wrong for some clients only --
        the kind of bug nobody reproduces.
        """
        for spelling, expected in (
            ("2026-09-02t07:30:00+08:00", "07:30"),
            ("2026-09-02T07:30:00.250+08:00", "07:30"),
            ("2026-09-02T07:30:00.250Z", "07:30"),
        ):
            self.assertEqual(vault_materializer._capture_clock(spelling),
                             expected, spelling)

    def test_no_second_offset_field_is_accepted(self) -> None:
        # The adjudication rejected a parallel `capture_offset_minutes`. The
        # request is closed, so a client that tries it is told, rather than
        # having the field ignored and filing to a page it did not intend.
        with self.assertRaises(quick_note_ingest.QuickNoteError) as caught:
            quick_note_ingest.validate_request(
                _request(capture_offset_minutes=480))
        self.assertEqual(caught.exception.code, "unknown_fields")


class MeetingQuickNoteTimecodeTests(unittest.TestCase):
    """Issue 2: in-meeting captures printed a measured-looking `00:00:00`."""

    def setUp(self) -> None:
        self.target = _obsidian_target()

    def _render(self, events) -> str:
        from transcription_queue import entity_links, person_identity
        return vault_materializer._render_context(
            events, self.target, person_identity.PersonDirectory({}),
            entity_links.EntityIndex({}))

    def test_a_note_without_an_offset_prints_no_timecode(self) -> None:
        events = [{
            "seq": 1, "event_type": vault_materializer.CONTEXT_EVENT_TYPE,
            "payload": {"kind": "quick_note",
                        "payload": {"text": "记得复核报价单"}},
        }]
        rendered = self._render(events)
        self.assertIn("记得复核报价单", rendered, "the fixture must render")
        # A fabricated zero looks exactly like a real measurement at the top of
        # a recording, which is the one place it is indistinguishable.
        self.assertNotIn("00:00:00", rendered, rendered)

    def test_a_real_zero_offset_still_prints_its_timecode(self) -> None:
        events = [{
            "seq": 1, "event_type": vault_materializer.CONTEXT_EVENT_TYPE,
            "payload": {"kind": "highlight", "media_offset_ms": 0,
                        "payload": {"text": "开场白"}},
        }]
        rendered = self._render(events)
        self.assertIn("`00:00:00`", rendered, rendered)

    def test_untimed_notes_sort_after_timed_ones(self) -> None:
        events = [
            {"seq": 1, "event_type": vault_materializer.CONTEXT_EVENT_TYPE,
             "payload": {"kind": "quick_note",
                         "payload": {"text": "无时间码"}}},
            {"seq": 2, "event_type": vault_materializer.CONTEXT_EVENT_TYPE,
             "payload": {"kind": "highlight", "media_offset_ms": 125000,
                         "payload": {"text": "有时间码"}}},
        ]
        rendered = self._render(events)
        lines = [line for line in rendered.splitlines() if line.startswith("- ")]
        self.assertEqual(len(lines), 2, rendered)
        # An untimed note used to sort above every measured one by virtue of a
        # zero nobody supplied.
        self.assertIn("有时间码", lines[0])
        self.assertIn("无时间码", lines[1])

    def test_media_offset_survives_the_request(self) -> None:
        request = quick_note_ingest.validate_request(
            _request(meeting_id=str(uuid.uuid4()), media_offset_ms=125000))
        self.assertEqual(request["media_offset_ms"], 125000)
        body = quick_note_ingest.build_context_body(
            quick_note_ingest.build_event(
                request, meeting_id=request["meeting_id"], inbox=False))
        self.assertEqual(body["media_offset_ms"], 125000)

    def test_media_offset_is_rejected_when_it_is_not_a_duration(self) -> None:
        for bad in (-1, "0", 1.5, True):
            with self.assertRaises(quick_note_ingest.QuickNoteError,
                                   msg=f"accepted {bad!r}") as caught:
                quick_note_ingest.validate_request(_request(media_offset_ms=bad))
            self.assertEqual(caught.exception.code, "invalid_media_offset")


class OcrProvenanceTests(unittest.TestCase):
    """Issue 3: OCR text was labelled 速记 and counted as a human note."""

    def test_ocr_capture_gets_its_own_context_kind(self) -> None:
        request = quick_note_ingest.validate_request(
            _request(meeting_id=str(uuid.uuid4()), source="ocr"))
        self.assertEqual(request["source"], "ocr", "fixture must be an OCR note")
        body = quick_note_ingest.build_context_body(
            quick_note_ingest.build_event(
                request, meeting_id=request["meeting_id"], inbox=False))
        self.assertEqual(body["kind"], "ocr_note")

    def test_typed_capture_keeps_the_quick_note_kind(self) -> None:
        request = quick_note_ingest.validate_request(
            _request(meeting_id=str(uuid.uuid4()), source="hotkey"))
        body = quick_note_ingest.build_context_body(
            quick_note_ingest.build_event(
                request, meeting_id=request["meeting_id"], inbox=False))
        self.assertEqual(body["kind"], "quick_note")

    def test_ocr_renders_with_a_distinct_label(self) -> None:
        from transcription_queue import entity_links, person_identity
        events = [{
            "seq": 1, "event_type": vault_materializer.CONTEXT_EVENT_TYPE,
            "payload": {"kind": "ocr_note", "media_offset_ms": 1000,
                        "payload": {"text": "从截图识别的一行"}},
        }]
        rendered = vault_materializer._render_context(
            events, _obsidian_target(),
            person_identity.PersonDirectory({}),
            entity_links.EntityIndex({}))
        self.assertIn("从截图识别的一行", rendered)
        self.assertIn("截图识别", rendered, rendered)
        # The whole point: a reader must not mistake machine output for
        # something a participant typed.
        self.assertNotIn("**速记**", rendered, rendered)

    def test_ocr_is_not_counted_as_a_human_quick_note(self) -> None:
        self.assertIn("quick_note", summary_ingest.QUICK_NOTE_KINDS)
        # The summary prompt files quick notes under a heading that claims a
        # participant wrote them by hand. Counting OCR there makes that claim
        # true by accident.
        self.assertNotIn("ocr_note", summary_ingest.QUICK_NOTE_KINDS)


class DeviceCodeErrorClassificationTests(unittest.TestCase):
    """Issue 4: device-code failures were attributed to `internal`."""

    def test_device_code_errors_are_provider_auth_errors(self) -> None:
        from transcription_queue import observability
        from transcription_queue.aad_device_code import (
            DeviceCodeError, SignInRequired,
        )
        from transcription_queue.core import ProviderError

        for factory in (lambda: DeviceCodeError("authorization_declined", "bad"),
                        lambda: SignInRequired("no token")):
            error = factory()
            self.assertIsInstance(error, ProviderError, type(error).__mro__)
            # `internal` means "this build cannot attribute the failure". An
            # operator reading it goes looking for a bug instead of opening the
            # settings pane and signing in.
            self.assertEqual(observability.error_code_for(error), "auth",
                             type(error).__name__)

    def test_auth_headers_labels_a_missing_sign_in_as_auth(self) -> None:
        from transcription_queue import aad_device_code, core

        class _Source:
            def __init__(self, *_args, **_kwargs) -> None:
                pass

            def get(self) -> str:
                raise aad_device_code.SignInRequired("not signed in")

        original = aad_device_code.DeviceCodeTokenSource
        aad_device_code.DeviceCodeTokenSource = _Source
        try:
            config = {"provider": "azure_speech", "auth_mode": "aad_device_code"}
            # Measured something: the config really selects the device-code
            # branch, so the exception below comes from it and not from an
            # unrelated credential lookup.
            self.assertEqual(core.auth_mode(config, "azure_speech"),
                             "aad_device_code")
            with self.assertRaises(core.ProviderError) as caught:
                core.auth_headers(config, "azure_speech", "AIMeetings")
        finally:
            aad_device_code.DeviceCodeTokenSource = original
        self.assertEqual(getattr(caught.exception, "contract_code", ""), "auth")


class SummaryRouteDocumentationTests(unittest.TestCase):
    """The docstring advertised a fallback route that no longer exists.

    In a repository whose third hard constraint is "no silent fallback", a
    comment promising one is worse than none: the next reader trusts it and
    looks for behaviour that cannot happen.
    """

    def test_summary_ingest_does_not_advertise_a_legacy_route(self) -> None:
        doc = summary_ingest.__doc__ or ""
        self.assertGreater(len(doc), 200, "module docstring must exist")
        # The exact claims the old text made, each of which described a second
        # route that had already been removed.
        for phrase in ("The two routes never both run",
                       "the legacy route survives",
                       "picks one, reports which"):
            self.assertNotIn(phrase, doc, phrase)
        self.assertIn("exactly one route", doc)

    def test_only_one_route_is_reported(self) -> None:
        source = (Path(__file__).resolve().parents[1]
                  / "transcription_queue" / "core.py").read_text(encoding="utf-8")
        self.assertIn('"route": "materializer"', source,
                      "the materializer route must still be reported")
        self.assertNotIn('"legacy_append"', source)


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
