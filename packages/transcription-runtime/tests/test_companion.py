"""The meeting board state, its request routing and the PNG hand-off (synthetic data only)."""

import json
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from transcription_queue import companion, core, local_summary
from transcription_queue.templates import BUILTIN_TEMPLATES

GATEWAY = "https://your-gateway.example.com"
STATE = {
    "topic": "发布计划", "brief": "定了安装包时间，测试待确认。", "keywords": ["安装包", "下周五"],
    "chapters": [{"at": "00:01", "title": "安装包", "summary": "下周五前完成。"}],
    "points": [{"at": "00:08", "text": "安装包：下周五"}],
    "decided": ["安装包下周五前完成"], "open": ["测试人力待确认"],
    "todos": [{"who": "张大伟", "what": "完成安装包", "due": "下周五", "at": "00:08"}],
    "screen": "", "map": {"t": "发布计划", "c": [{"t": "安装包", "c": [{"t": "截止：下周五"}]}]},
}
RESPONSE = {
    "phrases": [
        {"speaker": 0, "offsetMilliseconds": 1000, "durationMilliseconds": 3000, "text": "我是张大伟，过一下发布计划。"},
        {"speaker": 1, "offsetMilliseconds": 5000, "durationMilliseconds": 2000, "text": "Alex Chen here, sounds good."},
    ]
}


class RoutingTests(unittest.TestCase):
    def test_base_url_strips_api_paths(self):
        for endpoint in (GATEWAY, GATEWAY + "/", GATEWAY + "/v1", GATEWAY + "/v1/chat/completions",
                         GATEWAY + "/v1/messages"):
            self.assertEqual(companion.base_url(endpoint), GATEWAY)

    def test_claude_goes_to_messages_and_others_to_chat(self):
        self.assertEqual(companion.request_target({"endpoint": GATEWAY + "/v1/chat/completions", "model": "claude-sonnet-5"}),
                         (GATEWAY + "/v1/messages", True))
        self.assertEqual(companion.request_target({"endpoint": GATEWAY + "/v1/chat/completions", "model": "gpt-5.6"}),
                         (GATEWAY + "/v1/chat/completions", False))
        self.assertEqual(companion.request_target({"endpoint": GATEWAY, "model": "gpt-5.6"}),
                         (GATEWAY + "/v1/chat/completions", False))

    def test_ask_uses_the_ai_draft_credential_and_reads_both_shapes(self):
        config = {"ai_draft": {"enabled": True, "endpoint": GATEWAY, "model": "claude-sonnet-5", "api_key": "synthetic"}}
        seen = {}

        def post(url, headers, body, timeout):
            seen.update(url=url, headers=headers, body=json.loads(body))
            return {"content": [{"type": "text", "text": "{\"topic\":\"x\"}"}]}

        with mock.patch.object(core, "_resolve_auth_headers", return_value={"Authorization": "Bearer synthetic"}) as auth:
            text = companion.ask(config, "sys", "user", max_tokens=123, post=post)
        auth.assert_called_once()
        self.assertEqual(auth.call_args.args[1], "ai_draft")
        self.assertEqual(text, '{"topic":"x"}')
        self.assertEqual(seen["url"], GATEWAY + "/v1/messages")
        self.assertEqual(seen["headers"]["anthropic-version"], companion.ANTHROPIC_VERSION)
        self.assertEqual(seen["body"]["max_tokens"], 123)
        self.assertEqual(seen["body"]["system"], "sys")
        self.assertEqual(companion.response_text({"choices": [{"message": {"content": " ok "}}]}), "ok")

    def test_disabled_ai_draft_means_no_board(self):
        self.assertFalse(companion.enabled({"companion": {"enabled": True}, "ai_draft": {"enabled": False}}))
        self.assertTrue(companion.enabled({"companion": {"enabled": True},
                                           "ai_draft": {"enabled": True, "endpoint": GATEWAY, "model": "m"}}))

    def test_reasoning_models_get_no_temperature(self):
        # Azure OpenAI rejects a non-default temperature on reasoning models with
        # HTTP 400 unsupported_value; the template's 0.1 broke every summary.
        for model in ("gpt-6-luna-dz", "gpt-5.4-mini", "o3", "o4-mini", "azure/gpt-5"):
            with self.subTest(model=model):
                self.assertIsNone(companion.temperature_for({"model": model, "temperature": 0.1}))
                body = companion.request_body({"model": model, "temperature": 0.1}, "s", "u", 10, False)
                self.assertNotIn("temperature", body)
        self.assertEqual(companion.temperature_for({"model": "gpt-4.1", "temperature": 0.1}), 0.1)
        self.assertEqual(companion.temperature_for({"model": "claude-sonnet-5", "temperature": 0.2}), 0.2)
        self.assertIsNone(companion.temperature_for({"model": "gpt-4.1"}))


class ParseStateTests(unittest.TestCase):
    def test_parses_fenced_json_and_bounds_lists(self):
        raw = "```json\n" + json.dumps({**STATE, "keywords": [str(i) for i in range(30)],
                                        "chapters": [{"title": f"c{i}"} for i in range(20)]}) + "\n```"
        state = companion.parse_state(raw)
        self.assertEqual(len(state["keywords"]), 10)
        self.assertEqual(len(state["chapters"]), 12)

    def test_map_is_cut_at_depth_four_and_eight_children(self):
        node = {"t": "d0", "c": [{"t": "d1", "c": [{"t": "d2", "c": [{"t": "d3", "c": [{"t": "d4"}]}]}]}]}
        node["c"] += [{"t": f"x{i}"} for i in range(10)]
        parsed = companion.parse_map(node)
        self.assertEqual(len(parsed["c"]), 8)
        self.assertEqual(parsed["c"][0]["c"][0]["c"][0]["c"], [])

    def test_garbage_is_rejected(self):
        self.assertIsNone(companion.parse_state("not json"))
        self.assertIsNone(companion.parse_state("{}"))
        self.assertIsNone(companion.parse_state('{"topic": 5}'))

    def test_summary_section_is_plain_markdown(self):
        text = companion.summary_section(STATE)
        self.assertIn("### 已定", text)
        self.assertIn("- [ ] 完成安装包（张大伟），截止：下周五", text)
        self.assertIn("- `00:01` **安装包**：下周五前完成。", text)
        self.assertNotIn("📅", text)
        self.assertNotIn("[[", text)


class RenderTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="aime-cp-"))
        self.addCleanup(shutil.rmtree, self.root, True)
        self.renderer = self.root / "TapeMeet.exe"
        self.renderer.write_bytes(b"synthetic")

    def _run(self, payload, code=0):
        def run(command, **kwargs):
            self.assertEqual(command[1], "--render-overview")
            self.assertNotIn("shell", kwargs)
            Path(command[3]).write_bytes(payload)
            return mock.Mock(returncode=code)
        return run

    def test_png_is_accepted_and_moved_into_place(self):
        config = {"tools": {"overview_renderer": str(self.renderer)}}
        out = self.root / "a_overview.png"
        self.assertTrue(companion.render_overview(config, self.root / "a.json", out,
                                                  run=self._run(companion.PNG_SIGNATURE + b"data")))
        self.assertTrue(out.read_bytes().startswith(companion.PNG_SIGNATURE))
        self.assertEqual([p.name for p in self.root.iterdir() if p.name.startswith(".")], [])

    def test_non_png_or_failure_is_rejected(self):
        config = {"tools": {"overview_renderer": str(self.renderer)}}
        out = self.root / "a_overview.png"
        self.assertFalse(companion.render_overview(config, self.root / "a.json", out, run=self._run(b"<html>")))
        self.assertFalse(companion.render_overview(config, self.root / "a.json", out,
                                                   run=self._run(companion.PNG_SIGNATURE, code=1)))
        self.assertFalse(out.exists())
        self.assertFalse(companion.render_overview({}, self.root / "a.json", out))


class PostMeetingTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="aime-pm-"))
        self.addCleanup(shutil.rmtree, self.root, True)
        renderer = self.root / "TapeMeet.exe"
        renderer.write_bytes(b"synthetic")
        self.config = {
            "state_dir": str(self.root / "state"),
            "local_summary": {"enabled": True, "output_dir": str(self.root / "out")},
            "companion": {"enabled": True},
            "ai_draft": {"enabled": True, "endpoint": GATEWAY + "/v1/chat/completions", "model": "gpt-5.6"},
            "tools": {"overview_renderer": str(renderer)},
        }
        local_summary.write_from_transcription(
            self.config, source_hash="h" * 64, manifest_path="20261209_100000_meta.json",
            metadata={"title": "发布计划同步", "appName": "Zoom"}, response=RESPONSE, body="")
        self.out = self.root / "out"

    def _renderer(self, command, **kwargs):
        Path(command[3]).write_bytes(companion.PNG_SIGNATURE)
        return mock.Mock(returncode=0)

    def test_board_png_and_summary_section(self):
        calls = []

        def ask_model(config, system, user, max_tokens):
            calls.append(user)
            return json.dumps(STATE, ensure_ascii=False)

        status = companion.post_meeting(self.config, "h" * 64, fallback_body="fallback", ask_model=ask_model,
                                        run=self._renderer)
        self.assertEqual(status, {"state": True, "png": True, "summary": True})
        self.assertIn("说话人1: 我是张大伟", calls[0])
        doc = json.loads((self.out / "20261209_100000_companion.json").read_text(encoding="utf-8"))
        self.assertEqual(doc["schema"], "aimeetings-companion/1")
        self.assertFalse(doc["live"])
        self.assertEqual(doc["state"]["lines"], 2)
        self.assertEqual(len(doc["speakers"]), 2)
        summary = (self.out / "20261209_100000_summary.md").read_text(encoding="utf-8")
        self.assertIn("![一图流](20261209_100000_overview.png)", summary)
        self.assertIn("### 待办", summary)
        self.assertNotIn("fallback", summary)

        # Same transcript and model: the cached state is reused, no second request.
        companion.post_meeting(self.config, "h" * 64, ask_model=ask_model, run=self._renderer)
        self.assertEqual(len(calls), 1)

    def test_model_failure_keeps_the_draft_body(self):
        def ask_model(*args, **kwargs):
            raise core.RetryableError("synthetic outage")

        status = companion.post_meeting(self.config, "h" * 64, fallback_body="## AI 总结\n\n- 草稿", ask_model=ask_model)
        self.assertEqual(status, {"state": False, "png": False, "summary": True})
        summary = (self.out / "20261209_100000_summary.md").read_text(encoding="utf-8")
        self.assertIn("- 草稿", summary)
        self.assertNotIn("一图流", summary)

    def test_unparsable_answers_are_retried_once_with_more_room(self):
        caps = []

        def ask_model(config, system, user, max_tokens):
            caps.append(max_tokens)
            return "sorry"

        companion.post_meeting(self.config, "h" * 64, ask_model=ask_model)
        self.assertEqual(caps, [5000, 9000])

    def test_draft_fallback_body_is_plain(self):
        content = json.dumps({"draft_summary": ["定了时间"], "proposed_actions": ["张大伟写报告"]}, ensure_ascii=False)
        body = core._local_ai_body(content, BUILTIN_TEMPLATES["general"])
        self.assertIn("## AI 总结", body)
        self.assertIn("### 总结", body)
        self.assertIn("- [ ] 张大伟写报告", body)
        self.assertNotIn("[[", body)
        self.assertNotIn("📅", body)

    def test_summary_job_hook_never_fails(self):
        job = {"id": 3, "source_hash": "h" * 64}
        with mock.patch.object(companion, "post_meeting", side_effect=RuntimeError("boom")):
            core._write_local_board(job, self.config, "{}", BUILTIN_TEMPLATES["general"])


if __name__ == "__main__":
    unittest.main()
