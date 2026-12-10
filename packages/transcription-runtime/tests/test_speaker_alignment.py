"""Speaker identity across the overlapping windows of a very long recording.

Port of the macOS `PostTranscript.longChunks` / `link` / `assembleNumbered`
behaviour: neighbours share 180 seconds, and a later window's speaker takes
the identity it coincides with longest in that stretch.
"""

from __future__ import annotations

import dataclasses
import json
import shutil
import unittest
import uuid
from pathlib import Path
from unittest import mock

from transcription_queue import core, speaker_alignment as sa
from transcription_queue.provider_capabilities import CAPABILITIES

ROOT = Path(__file__).resolve().parents[1]
SCRATCH = ROOT / ".test-scratch"


def phrase(start: float, end: float, speaker: int, text: str) -> dict:
    return {"offsetMilliseconds": int(start * 1000),
            "durationMilliseconds": int((end - start) * 1000),
            "speaker": speaker, "text": text}


class WindowPlanTests(unittest.TestCase):
    def test_short_recording_is_one_window(self) -> None:
        self.assertEqual(sa.window_plan(3000.0), [(0.0, 3000.0)])

    def test_slightly_over_the_limit_becomes_two_near_equal_halves(self) -> None:
        plan = sa.window_plan(5000.0, 4800.0, 180.0)
        self.assertEqual(len(plan), 2)
        (s0, l0), (s1, l1) = plan
        self.assertEqual(s0, 0.0)
        self.assertAlmostEqual(s0 + l0, s1 + 180.0)
        self.assertAlmostEqual(s1 + l1, 5000.0)
        self.assertLess(abs(l0 - l1), 1.0)

    def test_every_window_fits_and_neighbours_share_the_overlap(self) -> None:
        total = 4 * 3600.0
        plan = sa.window_plan(total, 4800.0, 180.0)
        self.assertEqual(len(plan), 4)
        for (start, length), (next_start, _) in zip(plan, plan[1:]):
            self.assertLessEqual(length, 4800.0 + 1e-6)
            self.assertAlmostEqual(start + length, next_start + 180.0)
        self.assertAlmostEqual(plan[-1][0] + plan[-1][1], total)

    def test_overlap_not_shorter_than_a_window_is_refused(self) -> None:
        with self.assertRaises(ValueError):
            sa.window_plan(1000.0, 100.0, 100.0)

    def test_nothing_to_plan_for_empty_audio(self) -> None:
        self.assertEqual(sa.window_plan(0.0), [])


class LinkTests(unittest.TestCase):
    def _two_windows(self, later_phrases: list[dict]) -> list[sa.Part]:
        # Window 1 covers 0..1000 s, window 2 starts at 820 s (180 s shared).
        earlier = sa.Part(0.0, 1000.0, sa.pieces({"phrases": [
            phrase(10, 20, 1, "张大伟开场"),
            phrase(830, 900, 1, "张大伟在重叠里"),
            phrase(900, 990, 2, "Alex Chen 在重叠里"),
        ]}))
        later = sa.Part(820.0, 1000.0, sa.pieces({"phrases": later_phrases}))
        return [earlier, later]

    def test_speakers_follow_the_longest_shared_time(self) -> None:
        # The later window happens to number the two voices the other way round.
        parts = self._two_windows([
            phrase(10, 80, 2, "张大伟在重叠里"),
            phrase(80, 170, 1, "Alex Chen 在重叠里"),
            phrase(300, 320, 2, "张大伟之后"),
        ])
        maps = sa.link(parts)
        # `pieces` numbers each window's speakers by first appearance, so the
        # later window's 1 is the raw "2" (张大伟) and its 2 is Alex Chen.
        self.assertEqual(maps[1][1], maps[0][1])
        self.assertEqual(maps[1][2], maps[0][2])
        merged = sa.merge(parts)
        who = {p["text"]: p["speaker"] for p in merged["phrases"]}
        self.assertEqual(who["张大伟之后"], who["张大伟开场"])

    def test_linking_is_one_to_one(self) -> None:
        # Both later speakers overlap 张大伟 most; only one may take that identity.
        parts = self._two_windows([
            phrase(10, 60, 1, "a"),
            phrase(60, 79, 2, "b"),
        ])
        maps = sa.link(parts)
        self.assertEqual(maps[1][1], maps[0][1])
        self.assertNotEqual(maps[1][2], maps[0][1])

    def test_a_voice_heard_only_after_the_overlap_is_new(self) -> None:
        parts = self._two_windows([
            phrase(10, 80, 1, "张大伟在重叠里"),
            phrase(400, 420, 3, "新来的人"),
        ])
        maps = sa.link(parts)
        self.assertEqual(maps[1][1], maps[0][1])
        self.assertNotIn(maps[1][2], maps[0].values())

    def test_less_than_a_second_of_shared_time_does_not_link(self) -> None:
        parts = self._two_windows([phrase(79.5, 80.2, 1, "很短")])
        maps = sa.link(parts)
        self.assertNotIn(maps[1][1], maps[0].values())

    def test_windows_that_do_not_touch_are_not_linked(self) -> None:
        earlier = sa.Part(0.0, 100.0, sa.pieces({"phrases": [phrase(0, 50, 1, "a")]}))
        later = sa.Part(500.0, 100.0, sa.pieces({"phrases": [phrase(0, 50, 1, "b")]}))
        maps = sa.link([earlier, later], 180.0)
        self.assertNotEqual(maps[0][1], maps[1][1])


class MergeTests(unittest.TestCase):
    def test_the_shared_stretch_is_kept_once_on_the_recording_clock(self) -> None:
        earlier = sa.Part(0.0, 1000.0, sa.pieces({"phrases": [
            phrase(10, 20, 1, "张大伟开场"),
            phrase(900, 990, 2, "Alex Chen 在重叠里"),
        ]}))
        later = sa.Part(820.0, 1000.0, sa.pieces({"phrases": [
            phrase(80, 170, 1, "Alex Chen 在重叠里（重复）"),
            phrase(300, 320, 1, "Alex Chen 之后"),
            phrase(400, 420, 2, "李四"),
        ]}))
        merged = sa.merge([earlier, later])
        texts = [p["text"] for p in merged["phrases"]]
        self.assertEqual(texts, ["张大伟开场", "Alex Chen 在重叠里", "Alex Chen 之后", "李四"])
        self.assertEqual([p["speaker"] for p in merged["phrases"]], [1, 2, 2, 3])
        self.assertEqual(merged["phrases"][2]["offsetMilliseconds"], 1_120_000)
        self.assertEqual(merged["aimeetings_merge"],
                         {"windows": 2, "overlap_seconds": 180.0, "speakers": 3})

    def test_merged_response_reads_like_one_whole_file_response(self) -> None:
        earlier = sa.Part(0.0, 1000.0, sa.pieces({"phrases": [phrase(900, 990, 1, "甲")]}))
        later = sa.Part(820.0, 1000.0, sa.pieces({"phrases": [
            phrase(80, 170, 1, "甲（重复）"), phrase(200, 220, 1, "甲之后")]}))
        merged = sa.merge([earlier, later])
        text = core.transcript_text(merged)
        self.assertEqual(text.count("**Speaker 1:**"), 2)
        self.assertNotIn("Speaker 2", text)

    def test_text_only_window_keeps_its_lines_with_new_identities(self) -> None:
        earlier = sa.Part(0.0, 1000.0, sa.pieces({"phrases": [phrase(10, 20, 1, "甲")]}))
        degraded = sa.text_part(820.0, 1000.0,
                                "**Speaker 1:** 乙\n\n*[该片段转录失败，已跳过 30s]*\n\n**Speaker 2:** 丙")
        merged = sa.merge([earlier, degraded])
        self.assertEqual([p["text"] for p in merged["phrases"]],
                         ["甲", "乙", "*[该片段转录失败，已跳过 30s]*", "丙"])
        speakers = [p.get("speaker") for p in merged["phrases"]]
        self.assertEqual(speakers, [1, 2, None, 3])
        self.assertNotIn("offsetMilliseconds", merged["phrases"][1])


class TranscribeOverlappingTests(unittest.TestCase):
    """`transcribe_chunked` on a provider with a ceiling, with ffmpeg faked."""

    class _Provider:
        name = "azure_speech"
        supports_long_audio = True

        def __init__(self, responses: dict[str, object]) -> None:
            self.responses = responses
            self.uploaded: list[str] = []

        def transcribe(self, path: Path):
            self.uploaded.append(path.name)
            value = self.responses[path.name]
            if isinstance(value, Exception):
                raise value
            return value

    def setUp(self) -> None:
        self.root = SCRATCH / uuid.uuid4().hex
        self.stage = self.root / "stage"
        self.stage.mkdir(parents=True, exist_ok=True)
        self.source = self.root / "long.wav"
        self.source.write_bytes(b"\0" * 1024)

    def tearDown(self) -> None:
        shutil.rmtree(self.root, ignore_errors=True)
        if SCRATCH.exists() and not any(SCRATCH.iterdir()):
            SCRATCH.rmdir()

    def _fake_split(self, calls: list):
        def split(source, out_dir, plan, config):
            calls.append([tuple(round(x, 3) for x in window) for window in plan])
            out_dir.mkdir(parents=True, exist_ok=True)
            parts = []
            for index, _ in enumerate(plan):
                part = out_dir / f"window{index:03d}{source.suffix}"
                part.write_bytes(b"x")
                parts.append(part)
            return parts
        return split

    def _run(self, provider, total: float, calls: list, config: dict | None = None):
        with mock.patch.object(core, "probe_duration", return_value=total), \
                mock.patch.object(core, "_split_audio_windows", side_effect=self._fake_split(calls)):
            return core.transcribe_chunked(provider, self.source, self.stage, config or {})

    def test_a_recording_over_the_ceiling_is_linked_across_windows(self) -> None:
        total = CAPABILITIES["azure_speech"].max_audio_duration_seconds + 600.0
        calls: list = []
        plan = sa.window_plan(total, sa.LONG_CHUNK_SECONDS, sa.LONG_OVERLAP_SECONDS)
        self.assertEqual(len(plan), 2)
        second = plan[1][0]
        shared_at = plan[0][1] - 100.0  # 80 s into the overlap, earlier-window clock
        provider = self._Provider({
            "window000.wav": {"phrases": [
                phrase(5, 15, 1, "张大伟开场"),
                phrase(shared_at, shared_at + 60, 2, "Alex Chen 在重叠里"),
            ]},
            "window001.wav": {"phrases": [
                phrase(shared_at - second, shared_at - second + 60, 1, "重复"),
                phrase(500, 530, 1, "Alex Chen 之后"),
            ]},
        })
        merged = self._run(provider, total, calls)
        self.assertEqual(provider.uploaded, ["window000.wav", "window001.wav"])
        self.assertEqual([p["text"] for p in merged["phrases"]],
                         ["张大伟开场", "Alex Chen 在重叠里", "Alex Chen 之后"])
        self.assertEqual([p["speaker"] for p in merged["phrases"]], [1, 2, 2])
        self.assertFalse((self.stage / "windows").exists())

    def test_a_window_that_keeps_failing_degrades_to_text(self) -> None:
        total = CAPABILITIES["azure_speech"].max_audio_duration_seconds + 600.0
        provider = self._Provider({
            "window000.wav": {"phrases": [phrase(5, 15, 1, "甲")]},
            "window001.wav": RuntimeError("gateway closed the connection"),
        })
        with mock.patch.object(core, "_transcribe_chunk",
                               return_value="**Speaker 1:** 乙") as fallback:
            merged = self._run(provider, total, [])
        fallback.assert_called_once()
        self.assertEqual([p["text"] for p in merged["phrases"]], ["甲", "乙"])
        self.assertEqual([p["speaker"] for p in merged["phrases"]], [1, 2])

    def test_a_silent_window_contributes_nothing(self) -> None:
        total = CAPABILITIES["azure_speech"].max_audio_duration_seconds + 600.0
        provider = self._Provider({
            "window000.wav": {"phrases": [phrase(5, 15, 1, "甲")]},
            "window001.wav": core.EmptyTranscript("silence"),
        })
        merged = self._run(provider, total, [])
        self.assertEqual([p["text"] for p in merged["phrases"]], ["甲"])

    def test_a_permanent_error_is_not_swallowed(self) -> None:
        total = CAPABILITIES["azure_speech"].max_audio_duration_seconds + 600.0
        provider = self._Provider({
            "window000.wav": core.PermanentError("bad request"),
            "window001.wav": {"phrases": []},
        })
        with self.assertRaises(core.PermanentError):
            self._run(provider, total, [])
        # The cut windows stay behind for the next attempt.
        self.assertTrue((self.stage / "windows" / "manifest.json").is_file())

    def test_windows_already_transcribed_are_not_uploaded_again(self) -> None:
        total = CAPABILITIES["azure_speech"].max_audio_duration_seconds + 600.0
        calls: list = []
        provider = self._Provider({
            "window000.wav": {"phrases": [phrase(5, 15, 1, "甲")]},
            "window001.wav": RuntimeError("transient"),
        })
        with mock.patch.object(core, "_transcribe_chunk", side_effect=core.PermanentError("stop")):
            with self.assertRaises(core.PermanentError):
                self._run(provider, total, calls)
        cached = self.stage / "windows" / "window000.response.json"
        self.assertTrue(cached.is_file())
        self.assertIn("甲", json.loads(cached.read_text(encoding="utf-8"))["response"]["phrases"][0]["text"])
        provider.responses["window001.wav"] = {"phrases": [phrase(500, 510, 1, "乙")]}
        provider.uploaded.clear()
        merged = self._run(provider, total, calls)
        self.assertEqual(provider.uploaded, ["window001.wav"])
        self.assertEqual(len(calls), 1, "the recording was cut twice")
        self.assertEqual([p["text"] for p in merged["phrases"]], ["甲", "乙"])

    def test_window_size_respects_the_upload_size_ceiling(self) -> None:
        # The 1024-byte source is three times what this provider accepts.
        capabilities = dataclasses.replace(CAPABILITIES["azure_speech"], max_audio_bytes=1024 // 3)
        total = capabilities.max_audio_duration_seconds + 600.0
        calls: list = []
        provider = self._Provider({f"window{i:03d}.wav": {"phrases": []} for i in range(16)})
        with mock.patch.object(core, "capabilities_for", return_value=capabilities):
            self._run(provider, total, calls)
        plan = calls[0]
        self.assertGreaterEqual(len(plan), 4)
        self.assertTrue(all(length * 1024 / total <= capabilities.max_audio_bytes for _, length in plan))

    def test_falls_back_to_plain_windows_when_cutting_fails(self) -> None:
        total = CAPABILITIES["azure_speech"].max_audio_duration_seconds + 600.0
        provider = self._Provider({"long.wav": {"text": "whole"}})
        with mock.patch.object(core, "probe_duration", return_value=total), \
                mock.patch.object(core, "_split_audio_windows", return_value=[]), \
                mock.patch.object(core, "_split_audio", return_value=[]):
            result = core.transcribe_chunked(provider, self.source, self.stage, {})
        self.assertEqual(result, {"text": "whole"})


if __name__ == "__main__":
    unittest.main()
