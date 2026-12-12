"""Per-segment timing survives fast transcription.

``transcript_text`` renders a flat note body and throws every offset away, so
the audio a note describes cannot be navigated from the note. These tests pin
the sidecar that keeps the timing, and — just as importantly — pin that adding
it does not move a single byte of the body the user already reads.
"""

import json
import sys
import unittest
from pathlib import Path

from transcription_queue.core import transcript_text
from transcription_queue.timed_transcript import (
    final_transcript_segments,
    numbered_transcript_segments,
    stable_meeting_id,
    srt_from_segments,
    untimed_text_segments,
)

CONTRACTS_TESTS = (
    Path(__file__).resolve().parents[2] / "contracts" / "tests"
)
if str(CONTRACTS_TESTS) not in sys.path:
    sys.path.insert(0, str(CONTRACTS_TESTS))

# The contract suite owns the canonical hand-written validator (this repo does
# not depend on ``jsonschema``). Importing it rather than restating it means a
# schema change breaks this producer, which is the entire point of a contract.
from test_transcription_contracts import (  # noqa: E402
    _validate_final_transcript_segment,
)

MEETING = stable_meeting_id("a" * 64)
FAST_RESPONSE = {
    "phrases": [
        {
            "speaker": 1,
            "offsetMilliseconds": 0,
            "durationMilliseconds": 1920,
            "text": "先过一下路线图。",
        },
        {
            "speaker": 2,
            "offsetMilliseconds": 2000,
            "durationMilliseconds": 1500,
            "text": "好的，我来讲第一部分。",
        },
    ],
}


def _untimed(response, **kwargs):
    kwargs.setdefault("provider_name", "azure_speech")
    return untimed_text_segments(response, **kwargs)


def _segments(response, **kwargs):
    kwargs.setdefault("meeting_id", MEETING)
    kwargs.setdefault("provider_name", "azure_speech")
    kwargs.setdefault("produced_at", "2026-08-31T08:00:00+00:00")
    return final_transcript_segments(response, **kwargs)


class StableMeetingIDTests(unittest.TestCase):
    def test_derived_id_is_a_uuid4_shaped_string(self):
        # The runtime has no UUID for a job -- only a sha256 source hash -- and
        # a rerun must republish identical ids, so the id is derived rather than
        # minted. `uuid5` is the obvious derivation and this producer does not
        # use it.
        #
        # The reason is no longer the one this comment used to give. The
        # transcription schemas now admit v5, so *their* pattern would accept a
        # uuid5 here. The binding constraint is the other end: `meeting_id` is
        # shared with the meeting-journal contracts, which still admit v4 only,
        # and this id reaches them. So the pattern is read from a journal schema
        # rather than restated -- if the journal ever widens, this test stops
        # demanding something the system no longer needs.
        journal = json.loads(
            (
                Path(__file__).resolve().parents[2]
                / "contracts" / "schemas" / "meeting-event-v1.schema.json"
            ).read_text()
        )
        pattern = journal["properties"]["meeting_id"]["pattern"]
        self.assertIn("-4[0-9a-f]{3}-", pattern, "journal schema is no longer v4-only")
        value = stable_meeting_id("b" * 64)
        self.assertRegex(value, pattern)

    def test_same_source_hash_gives_the_same_id(self):
        self.assertEqual(stable_meeting_id("c" * 64), stable_meeting_id("c" * 64))

    def test_different_source_hashes_give_different_ids(self):
        self.assertNotEqual(stable_meeting_id("c" * 64), stable_meeting_id("d" * 64))


class TimingExtractionTests(unittest.TestCase):
    def test_offset_and_duration_become_start_and_end(self):
        segments = _segments(FAST_RESPONSE)
        self.assertEqual(
            [(item["start_ms"], item["end_ms"]) for item in segments],
            [(0, 1920), (2000, 3500)],
        )

    def test_text_matches_the_note_body_line_for_line(self):
        segments = _segments(FAST_RESPONSE)
        self.assertEqual(
            [item["text"] for item in segments],
            ["先过一下路线图。", "好的，我来讲第一部分。"],
        )

    def test_every_emitted_segment_satisfies_the_contract(self):
        for item in _segments(FAST_RESPONSE):
            _validate_final_transcript_segment(item, expected_meeting_id=MEETING)

    def test_segments_are_pinned_to_the_authoritative_fast_path(self):
        for item in _segments(FAST_RESPONSE):
            self.assertEqual(item["authority"], "authoritative")
            self.assertEqual(item["source"], "azure_speech_fast_transcription")
            self.assertEqual(item["provider_id"], "azure_speech")
            self.assertEqual(item["version"], 1)

    def test_tick_offsets_are_converted_to_milliseconds(self):
        # The batch transcription shape reports 100ns ticks. Copying the number
        # into start_ms would place a 1.2s phrase 12,000 seconds into the media.
        segments = _segments({
            "phrases": [
                {"offsetInTicks": 12000000, "durationInTicks": 19200000, "text": "x"},
            ],
        })
        self.assertEqual((segments[0]["start_ms"], segments[0]["end_ms"]), (1200, 3120))

    def test_segment_ids_are_stable_across_runs(self):
        first = _segments(FAST_RESPONSE)
        second = _segments(FAST_RESPONSE)
        self.assertEqual(
            [item["segment_id"] for item in first],
            [item["segment_id"] for item in second],
        )

    def test_segment_ids_are_unique_within_a_meeting(self):
        # Two identical phrases at different offsets must not collide, or the
        # consumer silently deduplicates a real line out of the transcript.
        segments = _segments({
            "phrases": [
                {"offsetMilliseconds": 0, "durationMilliseconds": 10, "text": "嗯"},
                {"offsetMilliseconds": 500, "durationMilliseconds": 10, "text": "嗯"},
            ],
        })
        self.assertEqual(len({item["segment_id"] for item in segments}), 2)


class DegenerateTimingTests(unittest.TestCase):
    def test_missing_duration_yields_a_zero_length_span_not_a_dropped_segment(self):
        segments = _segments({"phrases": [{"offsetMilliseconds": 4200, "text": "x"}]})
        self.assertEqual((segments[0]["start_ms"], segments[0]["end_ms"]), (4200, 4200))

    def test_negative_duration_never_inverts_the_span(self):
        # end_ms < start_ms is unrepresentable in the contract, so a provider
        # bug must degrade to a point, not to an invalid object.
        segments = _segments({
            "phrases": [{"offsetMilliseconds": 1000, "durationMilliseconds": -400, "text": "x"}],
        })
        self.assertEqual((segments[0]["start_ms"], segments[0]["end_ms"]), (1000, 1000))
        _validate_final_transcript_segment(segments[0])

    def test_negative_offset_is_not_usable_timing(self):
        # start_ms has minimum 0. Clamping to 0 would invent a placement that
        # the provider did not report, so the segment is dropped instead.
        self.assertEqual(
            _segments({"phrases": [{"offsetMilliseconds": -5, "durationMilliseconds": 10, "text": "x"}]}),
            [],
        )

    def test_non_numeric_timing_is_not_usable_timing(self):
        self.assertEqual(
            _segments({"phrases": [{"offsetMilliseconds": "PT1.2S", "text": "x"}]}),
            [],
        )

    def test_boolean_offset_is_not_a_number(self):
        self.assertEqual(
            _segments({"phrases": [{"offsetMilliseconds": True, "text": "x"}]}),
            [],
        )

    def test_float_milliseconds_are_rounded_to_integers(self):
        segments = _segments({
            "phrases": [{"offsetMilliseconds": 1000.6, "durationMilliseconds": 499.4, "text": "x"}],
        })
        self.assertIsInstance(segments[0]["start_ms"], int)
        self.assertIsInstance(segments[0]["end_ms"], int)
        _validate_final_transcript_segment(segments[0])

    def test_untimed_segments_are_dropped_but_timed_neighbours_survive(self):
        segments = _segments({
            "phrases": [
                {"offsetMilliseconds": 0, "durationMilliseconds": 100, "text": "有"},
                {"text": "没有"},
            ],
        })
        self.assertEqual([item["text"] for item in segments], ["有"])


class NoSidecarTests(unittest.TestCase):
    """An empty or all-zero sidecar reads as real data. Emit nothing instead."""

    def test_plain_string_transcript_emits_nothing(self):
        self.assertEqual(_segments("会议内容"), [])

    def test_untimed_segments_emit_nothing(self):
        self.assertEqual(
            _segments({"segments": [{"speaker": "A", "text": "one"}]}),
            [],
        )

    def test_unrecognised_payload_emits_nothing(self):
        self.assertEqual(_segments({"weird_field": "会议内容"}), [])

    def test_non_fast_providers_emit_nothing(self):
        # `source` is a const pinned to the fast path. Emitting for LiteLLM or
        # Azure OpenAI audio would launder another provider's output into an
        # authoritative fast-transcription segment — exactly what the contract
        # exists to make impossible.
        for provider in ("litellm_speech", "aoai_transcription", "openai", "azure"):
            with self.subTest(provider=provider):
                self.assertEqual(
                    _segments(FAST_RESPONSE, provider_name=provider), []
                )


class UntimedTextSegmentsTests(unittest.TestCase):
    """Tell "the provider reported no timing" apart from "we read the wrong keys".

    Both produce no sidecar, and the sidecar's absence is a normal, expected
    state — so a wrong timing-key guess is otherwise indistinguishable from a
    silent recording, on every job, forever. The keys in ``_TIMING_KEYS`` are
    taken from Azure's documentation and are not verified against a captured
    response, which makes that guess the most likely thing here to be wrong.

    Text that carried *no* timing is the signal: a fast-transcription response
    that produced words but not one usable span is not a quiet meeting, it is a
    parse that missed.
    """

    def test_a_fully_timed_response_reports_nothing(self):
        self.assertEqual(_untimed(FAST_RESPONSE), 0)

    def test_unknown_timing_keys_report_every_text_segment(self):
        # The exact shape of a wrong guess: real words, real timing, key names
        # this code does not know.
        response = {
            "phrases": [
                {"speaker": 1, "startTime": "00:00:00", "text": "先过一下路线图。"},
                {"speaker": 2, "startTime": "00:00:02", "text": "好的。"},
            ],
        }
        self.assertEqual(_segments(response), [], "precondition: no sidecar")
        self.assertEqual(_untimed(response), 2)

    def test_a_response_with_no_text_reports_nothing(self):
        # Silence is not a parse failure and must not cry wolf.
        for response in ("会议内容", {"weird_field": "x"}, {"phrases": []}):
            with self.subTest(response=response):
                self.assertEqual(_untimed(response), 0)

    def test_a_non_fast_provider_reports_nothing(self):
        # This path emits nothing by design, so untimed text is not a symptom.
        self.assertEqual(_untimed(FAST_RESPONSE, provider_name="litellm_speech"), 0)

    def test_a_non_fast_provider_reports_nothing_even_when_its_text_is_untimed(self):
        """The case that actually exercises the provider gate.

        The sibling test above passes a fully timed response, so it returns 0
        whether the gate is there or not — deleting the gate does not fail it.
        Untimed text is the only input that can tell the difference: without the
        gate this would report 2 and every non-fast job would print a warning
        about keys that were never going to apply to it.
        """
        untimed = {
            "phrases": [
                {"speaker": 1, "startTime": "00:00:00", "text": "先过一下路线图。"},
                {"speaker": 2, "startTime": "00:00:02", "text": "好的。"},
            ],
        }
        self.assertEqual(_untimed(untimed), 2, "precondition: fast path counts these")
        self.assertEqual(_untimed(untimed, provider_name="litellm_speech"), 0)

    def test_a_whitespace_only_phrase_is_not_a_missing_timestamp(self):
        """The emptiness guards are live, and this is the input that reaches them.

        ``numbered_transcript_segments`` rejects a phrase on its *raw* text but
        yields the *stripped* text, so ``{"text": "   "}`` survives the walk and
        arrives here as ``""``. A phrase of pure whitespace is therefore the only
        way an empty string gets this far — ``{"text": ""}`` is dropped upstream
        and never exercises these branches at all.

        Without the guard such a phrase counts as a text segment that lost its
        timing, and a meeting containing one blank phrase reports partial timing
        loss it did not suffer. That is the cry-wolf direction the whole
        diagnostic is built to avoid, so the guard is load-bearing rather than
        defensive decoration.
        """
        blank = {"phrases": [{"speaker": 1, "text": "   "}]}
        self.assertEqual(
            len(numbered_transcript_segments(blank)), 1,
            "precondition: the walk must yield this phrase, or the guard below "
            "is never reached and this test proves nothing",
        )
        self.assertEqual(
            numbered_transcript_segments(blank)[0][1], "",
            "precondition: it must arrive stripped to empty",
        )
        self.assertEqual(_untimed(blank), 0)

    def test_a_whitespace_only_phrase_never_becomes_a_segment(self):
        # The sidecar's consumer highlights the segment's text, so a blank one
        # is a row the user can land on that shows nothing.
        blank = {
            "phrases": [
                {"speaker": 1, "offsetMilliseconds": 0,
                 "durationMilliseconds": 500, "text": "   "},
                {"speaker": 2, "offsetMilliseconds": 500,
                 "durationMilliseconds": 500, "text": "有内容。"},
            ],
        }
        segments = _segments(blank)
        self.assertEqual(len(segments), 1)
        self.assertEqual(segments[0]["text"], "有内容。")

    def test_partial_timing_reports_only_the_untimed_ones(self):
        response = {
            "phrases": [
                {"speaker": 1, "offsetMilliseconds": 0,
                 "durationMilliseconds": 500, "text": "有时间戳。"},
                {"speaker": 2, "text": "没有时间戳。"},
            ],
        }
        self.assertEqual(len(_segments(response)), 1)
        self.assertEqual(_untimed(response), 1)


class SpeakerTagTests(unittest.TestCase):
    def test_speaker_tag_matches_the_note_body_numbering(self):
        segments = _segments(FAST_RESPONSE)
        self.assertEqual(
            [item["speaker_tag"] for item in segments],
            ["speaker-1", "speaker-2"],
        )
        body = transcript_text(FAST_RESPONSE)
        self.assertIn("**Speaker 1:** 先过一下路线图。", body)
        self.assertIn("**Speaker 2:** 好的，我来讲第一部分。", body)

    def test_undiarized_segments_omit_the_field_entirely(self):
        segments = _segments({
            "phrases": [{"offsetMilliseconds": 0, "durationMilliseconds": 10, "text": "x"}],
        })
        self.assertNotIn("speaker_tag", segments[0])

    def test_channel_zero_is_a_speaker(self):
        segments = _segments({
            "phrases": [
                {"channel": 0, "offsetMilliseconds": 0, "durationMilliseconds": 10, "text": "左"},
                {"channel": 1, "offsetMilliseconds": 20, "durationMilliseconds": 10, "text": "右"},
            ],
        })
        self.assertEqual(
            [item["speaker_tag"] for item in segments], ["speaker-1", "speaker-2"]
        )


class NoteBodyIsUnchangedTests(unittest.TestCase):
    """The hard requirement: this PR adds a sidecar, it does not touch what the
    user already sees. Byte-identical, not merely equivalent."""

    CASES = (
        {"segments": [{"speaker": "A", "text": "one"}, {"speaker": "B", "text": "two"},
                      {"speaker": "A", "text": "three"}]},
        {"segments": [{"channel": 0, "text": "left"}, {"channel": 1, "text": "right"}]},
        {"segments": [{"text": "nobody knows"}]},
        {"weird_field": "会议内容"},
        {"text": "  padded  "},
        {"displayText": "display"},
        {"transcript": "transcript"},
        {"segments": [{"nBest": [{"display": "best display", "lexical": "best lexical"}]}]},
        {"phrases": [{"speaker": 1, "text": "phrase one"}, {"speaker": 2, "text": "phrase two"}]},
        {"combinedPhrases": [{"text": "combined"}]},
        "plain string",
        FAST_RESPONSE,
    )

    # Captured from the pre-change implementation. If a refactor moves a byte
    # of the note body, this fails and the refactor is wrong, not the fixture.
    EXPECTED = (
        "**Speaker 1:** one\n\n**Speaker 2:** two\n\n**Speaker 1:** three",
        "**Speaker 1:** left\n\n**Speaker 2:** right",
        "nobody knows",
        '```json\n{\n  "weird_field": "会议内容"\n}\n```',
        "padded",
        "display",
        "transcript",
        "best display",
        "**Speaker 1:** phrase one\n\n**Speaker 2:** phrase two",
        "combined",
        "plain string",
        "**Speaker 1:** 先过一下路线图。\n\n**Speaker 2:** 好的，我来讲第一部分。",
    )

    def test_rendered_body_is_byte_identical_to_the_recorded_baseline(self):
        self.assertEqual(len(self.CASES), len(self.EXPECTED))
        for value, expected in zip(self.CASES, self.EXPECTED):
            with self.subTest(value=value):
                self.assertEqual(transcript_text(value).encode("utf-8"),
                                 expected.encode("utf-8"))


class SRTExportTests(unittest.TestCase):
    def test_srt_format_is_numbered_and_comma_timed(self):
        segments = _segments({
            "phrases": [
                {"speaker": 7, "offsetMilliseconds": 3_661_234,
                 "durationMilliseconds": 1500, "text": "第一行\n\n第二行"},
                {"speaker": 8, "offsetMilliseconds": 3_663_000,
                 "durationMilliseconds": 250, "text": "好的。"},
            ],
        })

        self.assertEqual(
            srt_from_segments(segments),
            "1\n01:01:01,234 --> 01:01:02,734\n"
            "Speaker 1: 第一行\n第二行\n\n"
            "2\n01:01:03,000 --> 01:01:03,250\n"
            "Speaker 2: 好的。\n",
        )

    def test_zero_and_inverted_spans_are_skipped_without_number_gaps(self):
        self.assertEqual(
            srt_from_segments([
                {"start_ms": 1000, "end_ms": 1000, "text": "point"},
                {"start_ms": 2000, "end_ms": 1500, "text": "inverted"},
                {"start_ms": 3000, "end_ms": 3500, "text": "valid"},
            ]),
            "1\n00:00:03,000 --> 00:00:03,500\nvalid\n",
        )


class VTTExportTests(unittest.TestCase):
    def test_vtt_format_uses_dot_timestamps_voice_spans_and_escapes_html(self):
        from transcription_queue.timed_transcript import vtt_from_segments

        segments = _segments({
            "phrases": [
                {"speaker": 7, "offsetMilliseconds": 3_661_234,
                 "durationMilliseconds": 1500, "text": "第一行 & <tag>\n\n第二行 --> ok"},
                {"speaker": 8, "offsetMilliseconds": 3_663_000,
                 "durationMilliseconds": 250, "text": "好的。"},
            ],
        })

        self.assertEqual(
            vtt_from_segments(segments),
            "WEBVTT\n\n"
            "01:01:01.234 --> 01:01:02.734\n"
            "<v Speaker 1>第一行 &amp; &lt;tag&gt;\n第二行 --&gt; ok\n\n"
            "01:01:03.000 --> 01:01:03.250\n"
            "<v Speaker 2>好的。\n",
        )

    def test_vtt_skips_invalid_spans_and_handles_empty(self):
        from transcription_queue.timed_transcript import vtt_from_segments

        self.assertEqual(vtt_from_segments([]), "WEBVTT\n")
        self.assertEqual(
            vtt_from_segments([
                {"start_ms": -10, "end_ms": 500, "text": "neg"},
                {"start_ms": 1000, "end_ms": 1000, "text": "zero"},
                {"start_ms": 2000, "end_ms": 2500, "text": "valid"},
            ]),
            "WEBVTT\n\n00:00:02.000 --> 00:00:02.500\nvalid\n",
        )


class SidecarSerialisationTests(unittest.TestCase):
    def test_sidecar_is_a_json_array_of_contract_objects(self):
        from transcription_queue.timed_transcript import segments_json

        payload = json.loads(segments_json(_segments(FAST_RESPONSE)))
        self.assertIsInstance(payload, list)
        self.assertEqual(len(payload), 2)
        for item in payload:
            _validate_final_transcript_segment(item, expected_meeting_id=MEETING)

    def test_sidecar_keeps_chinese_text_unescaped(self):
        from transcription_queue.timed_transcript import segments_json

        self.assertIn("先过一下路线图。", segments_json(_segments(FAST_RESPONSE)))


if __name__ == "__main__":
    unittest.main()
