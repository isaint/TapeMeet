"""`<stem>_summary.md`: the local meeting summary (synthetic data only)."""

import json
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from transcription_queue import core, local_summary

# Synthetic two-person meeting; names are fictional.
RESPONSE = {
    "phrases": [
        {"speaker": 0, "offsetMilliseconds": 1000, "durationMilliseconds": 3000, "text": "大家好，我是张大伟，今天过一下发布计划。"},
        {"speaker": 1, "offsetMilliseconds": 5000, "durationMilliseconds": 2000, "text": "Sounds good, Alex Chen here."},
        {"speaker": 0, "offsetMilliseconds": 8000, "durationMilliseconds": 4000, "text": "第一项是安装包，下周五前完成。"},
        {"speaker": 1, "offsetMilliseconds": 13000, "durationMilliseconds": 2000, "text": "我来跟进测试。"},
    ]
}
METADATA = {"title": "发布计划同步", "appName": "Microsoft Teams", "startedAt": "2026-12-09T02:00:00Z"}


def _config(root: Path, **extra):
    config = {"state_dir": str(root / "state"), "local_summary": {"enabled": True, "output_dir": str(root / "out")}}
    config.update(extra)
    return config


class StemAndRowsTests(unittest.TestCase):
    def test_stem_comes_from_the_capture_manifest(self):
        self.assertEqual(local_summary.recording_stem(r"C:\rec\20261209_100000_meta.json"), "20261209_100000")
        self.assertEqual(local_summary.recording_stem("/x/import-1.intake.json"), "import-1")

    def test_rows_keep_speaker_numbers_and_timing(self):
        rows = local_summary.transcript_rows(RESPONSE)
        self.assertEqual([row["speaker"] for row in rows], [1, 2, 1, 2])
        self.assertEqual(rows[2]["start"], 8.0)
        self.assertEqual(rows[2]["end"], 12.0)

    def test_rows_fall_back_to_the_rendered_body(self):
        body = "**Speaker 1:** 第一句\n\n**Speaker 2:** second line\n\n*[该片段转录失败，已跳过 30s]*"
        rows = local_summary.transcript_rows({"text": body}, body)
        self.assertEqual([(row["speaker"], row["text"]) for row in rows], [(1, "第一句"), (2, "second line")])
        self.assertIsNone(rows[0]["start"])

    def test_labels_rename_speakers_and_renumber_around_me(self):
        rows = [{"speaker": n} for n in (1, 2, 3, 2)]
        self.assertEqual(local_summary.speaker_labels(rows), {1: "说话人1", 2: "说话人2", 3: "说话人3"})
        self.assertEqual(local_summary.speaker_labels(rows, me=2), {1: "说话人1", 2: "我", 3: "说话人2"})


class ShareTests(unittest.TestCase):
    def test_weight_counts_cjk_characters_and_latin_words(self):
        self.assertEqual(local_summary.weight("你好 world 2026"), 4)
        self.assertEqual(local_summary.weight("。，"), 0)

    def test_share_is_sorted_by_amount(self):
        share = local_summary.speaker_share([
            {"who": "说话人1", "at": 0, "text": "一二三四"},
            {"who": "说话人2", "at": 1, "text": "一二三四五六"},
            {"who": "说话人1", "at": 2, "text": "五六"},
            {"who": "说话人2", "at": 3, "text": "。"},
        ])
        self.assertEqual([(e["name"], e["lines"]) for e in share], [("说话人1", 2), ("说话人2", 1)])
        self.assertAlmostEqual(sum(e["share"] for e in share), 1.0)


class DetectMeTests(unittest.TestCase):
    ROWS = [
        {"speaker": 1, "start": 0.0, "end": 1.0},
        {"speaker": 2, "start": 1.0, "end": 2.0},
        {"speaker": 1, "start": 2.0, "end": 3.0},
        {"speaker": 2, "start": 3.0, "end": 4.0},
    ]

    @staticmethod
    def _envelopes(mic_loud_in):
        bins = int(1 / local_summary.ENVELOPE_BIN_SECONDS)
        mic, app = [], []
        for second in range(4):
            loud = second in mic_loud_in
            mic += [0.3 if loud else 0.01] * bins
            app += [0.01 if loud else 0.3] * bins
        return mic, app

    def test_the_microphone_speaker_is_me(self):
        mic, app = self._envelopes({1, 3})
        self.assertEqual(local_summary.detect_me(self.ROWS, mic, app), 2)

    def test_no_clear_winner_means_no_me(self):
        bins = int(4 / local_summary.ENVELOPE_BIN_SECONDS)
        self.assertIsNone(local_summary.detect_me(self.ROWS, [0.2] * bins, [0.2] * bins))

    def test_mic_delay_shifts_the_microphone_timeline(self):
        # The mic started 1s after the app: mic second 0 is mix second 1.
        mic, app = self._envelopes({0, 2})
        _, app = self._envelopes({1, 3})
        self.assertEqual(local_summary.detect_me(self.ROWS, mic, app, mic_delay_seconds=1.0), 2)


class MarkdownTests(unittest.TestCase):
    def test_layout_follows_the_mac_summary(self):
        segments = [
            {"at": 1, "me": False, "who": "说话人1", "text": "第一句"},
            {"at": 3, "me": False, "who": "说话人1", "text": "第二句"},
            {"at": 65, "me": True, "who": "我", "text": "收到"},
        ]
        text = local_summary.markdown(title="周会", app="Zoom", started="", stem="20261209_100000",
                                      body="## AI 总结\n\n- 要点", segments=segments, overview=True)
        order = [text.index(marker) for marker in (
            "generated_by: TapeMeet", "![一图流](20261209_100000_overview.png)", "## 谁说了多少", "## AI 总结",
            local_summary.FULL_TEXT_HEADING)]
        self.assertEqual(order, sorted(order))
        self.assertIn("**说话人1** `00:00:01`  \n第一句\n第二句", text)
        self.assertIn("**我** `00:01:05`  \n收到", text)
        self.assertNotIn("[[", text)

    def test_one_speaker_has_no_share_section_and_quotes_are_escaped(self):
        text = local_summary.markdown(title='A "quoted" title', app="", started="", stem="s", body="",
                                      segments=[{"at": 0, "who": "说话人1", "text": "x"}], overview=False)
        self.assertNotIn("谁说了多少", text)
        self.assertNotIn("一图流", text)
        self.assertIn('title: "A \\"quoted\\" title"', text)


class WriteTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="aime-ls-"))
        self.addCleanup(shutil.rmtree, self.root, True)

    def test_disabled_without_opt_in_or_folder(self):
        self.assertFalse(local_summary.enabled({"state_dir": "x"}))
        self.assertFalse(local_summary.enabled({"local_summary": {"enabled": True}}))
        self.assertTrue(local_summary.enabled({"local_summary": {"enabled": True}, "vault_root": str(self.root)}))

    def test_write_then_add_the_ai_section(self):
        config = _config(self.root)
        path = local_summary.write_from_transcription(
            config, source_hash="h" * 64, manifest_path=str(self.root / "20261209_100000_meta.json"),
            metadata=METADATA, response=RESPONSE, body="")
        self.assertEqual(path, self.root / "out" / "20261209_100000_summary.md")
        text = path.read_text(encoding="utf-8")
        self.assertIn('title: "发布计划同步"', text)
        self.assertIn("- 说话人1：", text)
        self.assertIn("**说话人2** `00:00:05`", text)
        post = json.loads((self.root / "out" / "20261209_100000_post_transcript.json").read_text(encoding="utf-8"))
        self.assertEqual(post["schema"], local_summary.POST_TRANSCRIPT_SCHEMA)
        self.assertEqual(len(post["segments"]), 4)

        local_summary.update_ai_body(config, "h" * 64, "## AI 总结（按会后转写整理，待核对）\n\n- 安装包下周五前完成")
        text = path.read_text(encoding="utf-8")
        self.assertLess(text.index("## AI 总结"), text.index(local_summary.FULL_TEXT_HEADING))

        # A re-transcription keeps the AI section that was already written.
        local_summary.write_from_transcription(
            config, source_hash="h" * 64, manifest_path=str(self.root / "20261209_100000_meta.json"),
            metadata=METADATA, response=RESPONSE, body="")
        self.assertIn("安装包下周五前完成", path.read_text(encoding="utf-8"))

    def test_the_publish_hook_never_fails_the_job(self):
        config = _config(self.root)
        job = {"id": 7, "source_hash": "h" * 64, "manifest_path": "x_meta.json", "kind": "capture"}
        with mock.patch.object(local_summary, "write_from_transcription", side_effect=OSError("disk full")):
            core._write_local_summary(job, config, METADATA, RESPONSE, "", {})

    def test_the_publish_hook_writes_the_summary(self):
        config = _config(self.root)
        job = {"id": 7, "source_hash": "h" * 64, "manifest_path": str(self.root / "20261209_100000_meta.json"),
               "kind": "capture"}
        core._write_local_summary(job, config, METADATA, RESPONSE, "", {})
        self.assertTrue((self.root / "out" / "20261209_100000_summary.md").is_file())


@unittest.skipUnless(shutil.which("ffmpeg"), "ffmpeg is not on PATH")
class EnvelopeTests(unittest.TestCase):
    def test_envelope_of_a_generated_tone(self):
        import subprocess

        with tempfile.TemporaryDirectory() as raw:
            path = Path(raw) / "tone.wav"
            subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "sine=frequency=440:duration=1",
                            str(path)], check=True)
            envelope = local_summary.energy_envelope(path, {"tools": {}})
        self.assertIsNotNone(envelope)
        self.assertAlmostEqual(len(envelope), 10, delta=1)
        self.assertGreater(min(envelope[1:-1]), 0.01)


if __name__ == "__main__":
    unittest.main()
