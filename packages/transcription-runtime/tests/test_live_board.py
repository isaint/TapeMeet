"""The opt-in board during a meeting: audio windows, screen notes, the API.

All network calls are faked: the provider and the text model are plain
functions. Names and content are synthetic.
"""

from __future__ import annotations

import http.client
import io
import json
import shutil
import unittest
import uuid
import wave
from pathlib import Path
from unittest import mock

from transcription_queue import companion, live_board, local_summary
from transcription_queue.control_api import start_control_server
from transcription_queue.core import EmptyTranscript, QueueDB

ROOT = Path(__file__).resolve().parents[1]
SCRATCH = ROOT / ".test-scratch"

STATE = json.dumps({
    "topic": "季度复盘", "brief": "张大伟和 Alex Chen 过了一遍进度",
    "chapters": [{"at": "00:10", "title": "进度", "summary": "进度正常"}],
    "todos": [{"who": "Alex Chen", "what": "补齐测试", "due": "周五", "at": "00:20"}],
    "map": {"t": "季度复盘", "c": [{"t": "进度", "c": [{"t": "正常"}]}]},
}, ensure_ascii=False)


def wav(seconds: float) -> bytes:
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as writer:
        writer.setnchannels(1)
        writer.setsampwidth(2)
        writer.setframerate(16000)
        writer.writeframes(b"\0\0" * int(16000 * seconds))
    return buffer.getvalue()


def phrase(start: float, end: float, speaker: int, text: str) -> dict:
    return {"offsetMilliseconds": int(start * 1000), "durationMilliseconds": int((end - start) * 1000),
            "speaker": speaker, "text": text}


class LiveBoardTests(unittest.TestCase):
    def setUp(self) -> None:
        self.root = SCRATCH / uuid.uuid4().hex
        self.out = self.root / "AIME"
        self.root.mkdir(parents=True)
        self.config = {
            "state_dir": str(self.root / "state"),
            "vault_root": str(self.out),
            "ai_draft": {"enabled": True, "endpoint": "https://your-gateway.example.com/v1/chat/completions",
                         "model": "gpt-5.6"},
            "companion": {"enabled": True, "live_enabled": True, "screen_watch": True},
        }
        self.prompts: list = []

    def tearDown(self) -> None:
        shutil.rmtree(self.root, ignore_errors=True)
        if SCRATCH.exists() and not any(SCRATCH.iterdir()):
            SCRATCH.rmdir()
        live_board._last_image.clear()

    def ask(self, config, system, user, **_kwargs):
        self.prompts.append((system, user))
        return STATE

    def window(self, offset, seconds, phrases, **kwargs):
        return live_board.accept_audio(
            self.config, "20261209_101500", offset, wav(1.0),
            meta={"title": "季度复盘", "app": "Microsoft Teams", "started": "2026-12-09T02:15:00Z"},
            transcribe=lambda path: {"phrases": phrases}, probe=lambda path: seconds,
            ask_model=self.ask, **kwargs)

    def test_off_by_default(self) -> None:
        for change in ({"live_enabled": False}, {"enabled": False}):
            config = {**self.config, "companion": {**self.config["companion"], **change}}
            with self.assertRaises(live_board.LiveBoardError) as raised:
                live_board.accept_audio(config, "s", 0.0, wav(1.0))
            self.assertEqual(raised.exception.status, 409)
        without_model = {**self.config, "ai_draft": {"enabled": False}}
        self.assertFalse(live_board.live_enabled(without_model))
        self.assertFalse(live_board.screen_enabled(
            {**self.config, "companion": {"enabled": True, "live_enabled": True}}))

    def test_first_window_writes_a_live_board(self) -> None:
        result = self.window(0.0, 240.0, [phrase(1, 5, 1, "张大伟：开始吧"), phrase(6, 9, 2, "Alex Chen：好")])
        self.assertEqual(result["status"], "updated")
        document = json.loads((self.out / "20261209_101500_companion.json").read_text(encoding="utf-8"))
        self.assertTrue(document["live"])
        self.assertEqual(document["schema"], companion.SCHEMA)
        self.assertEqual(document["title"], "季度复盘")
        self.assertEqual(document["state"]["topic"], "季度复盘")
        self.assertEqual(document["state"]["lines"], 2)
        self.assertEqual(document["state"]["updatedAt"], 240.0)
        self.assertEqual({s["name"] for s in document["speakers"]}, {"说话人1", "说话人2"})
        self.assertIn("还没有，这是第一段", self.prompts[0][1])
        self.assertIs(self.prompts[0][0], companion.RECAP_SYSTEM)

    def test_next_window_links_speakers_and_drops_the_overlap(self) -> None:
        self.window(0.0, 240.0, [phrase(200, 235, 1, "张大伟在说"), phrase(236, 239, 2, "Alex Chen 插话")])
        # The next window starts 20 s before the last one ended and numbers
        # the voices the other way round.
        self.window(220.0, 260.0, [phrase(0, 15, 2, "张大伟在说（重复）"), phrase(16, 19, 1, "Alex Chen 插话（重复）"),
                                   phrase(40, 50, 2, "张大伟接着说")])
        value = live_board.load(self.config, "20261209_101500")
        texts = [line["text"] for line in value["lines"]]
        self.assertEqual(texts, ["张大伟在说", "Alex Chen 插话", "张大伟接着说"])
        self.assertEqual(value["lines"][2]["speaker"], value["lines"][0]["speaker"])
        self.assertEqual(value["lines"][2]["at"], 260.0)
        self.assertEqual(value["covered_until"], 480.0)
        self.assertIn("上一版状态", self.prompts[1][1])
        self.assertIn("[00:04:20] 说话人1: 张大伟接着说", self.prompts[1][1])
        self.assertNotIn("重复", self.prompts[1][1])

    def test_silence_does_not_call_the_model(self) -> None:
        def silent(_path):
            raise EmptyTranscript("silence")

        result = live_board.accept_audio(self.config, "s1", 0.0, wav(1.0), transcribe=silent,
                                         probe=lambda _p: 240.0, ask_model=self.ask)
        self.assertEqual(result["status"], "unchanged")
        self.assertEqual(self.prompts, [])

    def test_transcription_failure_is_a_status_and_the_window_file_is_gone(self) -> None:
        def broken(_path):
            raise RuntimeError("must not leak: transcript text")

        with self.assertRaises(live_board.LiveBoardError) as raised:
            live_board.accept_audio(self.config, "s2", 0.0, wav(1.0), transcribe=broken,
                                    probe=lambda _p: 240.0, ask_model=self.ask)
        self.assertEqual(raised.exception.code, "transcription_failed")
        self.assertEqual(list((self.root / "state" / "live-board").glob(".window-*")), [])

    def test_window_length_falls_back_to_the_wav_header(self) -> None:
        result = live_board.accept_audio(self.config, "s3", 10.0, wav(2.0),
                                         transcribe=lambda _p: {"phrases": [phrase(0, 1, 1, "甲")]},
                                         probe=lambda _p: None, ask_model=self.ask)
        self.assertEqual(result["updatedAt"], 12.0)

    def test_the_post_meeting_board_is_never_overwritten(self) -> None:
        self.out.mkdir(parents=True)
        final = self.out / "20261209_101500_companion.json"
        final.write_text(json.dumps({"live": False, "state": {}}), encoding="utf-8")
        result = self.window(0.0, 240.0, [phrase(1, 5, 1, "甲")])
        self.assertIsNone(result["companion"])
        self.assertFalse(json.loads(final.read_text(encoding="utf-8"))["live"])

    def test_invalid_requests(self) -> None:
        for stem in ("", "../x", "a/b", "a\\b", "x" * 200):
            with self.assertRaises(live_board.LiveBoardError):
                live_board.accept_audio(self.config, stem, 0.0, wav(1.0))
        with self.assertRaises(live_board.LiveBoardError):
            live_board.accept_audio(self.config, "ok", -1.0, wav(1.0))
        with self.assertRaises(live_board.LiveBoardError):
            live_board.accept_screen(self.config, "ok", 0.0, b"GIF89a....")

    def test_busy_stem_is_refused_not_queued(self) -> None:
        lock = live_board._lock("busy")
        lock.acquire()
        try:
            with self.assertRaises(live_board.LiveBoardError) as raised:
                live_board.accept_audio(self.config, "busy", 0.0, wav(1.0))
            self.assertEqual(raised.exception.code, "live_board_busy")
        finally:
            lock.release()

    def test_screen_note_is_kept_as_text_and_fed_to_the_next_update(self) -> None:
        image = b"\xff\xd8\xff\xe0" + b"synthetic-jpeg"

        def vision(config, system, user, **_kwargs):
            self.prompts.append((system, user))
            return "第 3 页：Q4 目标 120 万，Contoso 项目进度 80%"

        result = live_board.accept_screen(self.config, "20261209_101500", 300.0, image, ask_model=vision)
        self.assertEqual(result, {"status": "noted", "pages": 1})
        system, content = self.prompts[0]
        self.assertIs(system, live_board.SCREEN_SYSTEM)
        self.assertEqual(content[1]["type"], "image_url")
        self.assertTrue(content[1]["image_url"]["url"].startswith("data:image/jpeg;base64,"))
        # The same picture again is not sent.
        self.assertEqual(live_board.accept_screen(self.config, "20261209_101500", 360.0, image,
                                                  ask_model=vision)["status"], "unchanged")
        self.assertEqual(len(self.prompts), 1)
        # No image bytes anywhere on disk.
        for path in self.root.rglob("*"):
            if path.is_file():
                self.assertNotIn(b"synthetic-jpeg", path.read_bytes())
        self.window(240.0, 240.0, [phrase(1, 5, 1, "甲")])
        self.assertIn("【屏幕记录】\n[00:05:00] 第 3 页", self.prompts[-1][1])
        document = json.loads((self.out / "20261209_101500_companion.json").read_text(encoding="utf-8"))
        self.assertEqual(document["state"]["pages"], 1)

    def test_vision_blocks_follow_the_routed_api(self) -> None:
        claude = {**self.config, "ai_draft": {**self.config["ai_draft"], "model": "claude-sonnet-5"}}
        blocks = live_board.vision_content(claude, b"\x89PNG\r\n\x1a\nxx", "image/png")
        self.assertEqual(blocks[0]["type"], "image")
        self.assertEqual(blocks[0]["source"]["media_type"], "image/png")

    def test_empty_screen_is_not_recorded(self) -> None:
        result = live_board.accept_screen(self.config, "s4", 0.0, b"\xff\xd8\xffblank",
                                          ask_model=lambda *a, **k: "无共享内容")
        self.assertEqual(result["status"], "empty")
        self.assertEqual(live_board.load(self.config, "s4")["screens"], [])

    def test_post_meeting_uses_screen_notes_then_discards_the_working_state(self) -> None:
        live_board.accept_screen(self.config, "20261209_101500", 60.0, b"\xff\xd8\xffpage",
                                 ask_model=lambda *a, **k: "第 1 页：路线图")
        record = {"dir": str(self.out), "stem": "20261209_101500", "title": "季度复盘", "app": "Microsoft Teams",
                  "started": "2026-12-09T02:15:00Z", "body": "**Speaker 1:** 甲", "ai_body": ""}
        self.out.mkdir(parents=True, exist_ok=True)
        local_summary.save_record(self.config, "h" * 64, record)
        local_summary.write_post_transcript(self.out, "20261209_101500",
                                            [{"at": 1.0, "me": False, "who": "说话人1", "text": "甲"}],
                                            me_detected=False)
        status = companion.post_meeting(self.config, "h" * 64, ask_model=self.ask, run=lambda *a, **k: None)
        self.assertTrue(status["state"])
        self.assertIn("【屏幕记录】", self.prompts[-1][1])
        self.assertFalse(live_board.state_path(self.config, "20261209_101500").exists())
        document = json.loads((self.out / "20261209_101500_companion.json").read_text(encoding="utf-8"))
        self.assertFalse(document["live"])
        self.assertEqual(document["state"]["pages"], 1)


class LiveBoardAPITests(unittest.TestCase):
    def setUp(self) -> None:
        self.root = SCRATCH / uuid.uuid4().hex
        state = self.root / "state"
        state.mkdir(parents=True)
        QueueDB(state / "queue.sqlite3").close()
        self.config = {
            "state_dir": str(state),
            "vault_root": str(self.root / "AIME"),
            "control_api": {"port": 0, "token_file": str(state / "control.token"),
                            "endpoint_file": str(state / "control.endpoint.json")},
            "ai_draft": {"enabled": True, "endpoint": "https://your-gateway.example.com", "model": "gpt-5.6"},
            "companion": {"enabled": True, "live_enabled": False},
        }
        self.server, self.thread = start_control_server(self.config, state / "queue.sqlite3")
        self.port = self.server.server_address[1]
        self.token = (state / "control.token").read_text(encoding="utf-8")

    def tearDown(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)
        shutil.rmtree(self.root, ignore_errors=True)
        if SCRATCH.exists() and not any(SCRATCH.iterdir()):
            SCRATCH.rmdir()

    def request(self, method, path, body=None, token=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        conn.request(method, path, body=body, headers={"Authorization": f"Bearer {token or self.token}"})
        response = conn.getresponse()
        payload = json.loads(response.read().decode("utf-8"))
        conn.close()
        return response.status, payload

    def enable(self, **values) -> None:
        with self.server.config_lock:
            self.server.config["companion"] = {"enabled": True, "live_enabled": True, **values}

    def test_settings_report_off_by_default(self) -> None:
        status, payload = self.request("GET", "/v1/live-board/settings")
        self.assertEqual(status, 200)
        self.assertEqual(payload, {"live": False, "screen": False, "intervalMinutes": 4.0})

    def test_disabled_board_refuses_audio(self) -> None:
        status, payload = self.request("POST", "/v1/live-board/audio?stem=s&offset=0", body=wav(0.5))
        self.assertEqual((status, payload), (409, {"error": "live_board_disabled"}))

    def test_requires_the_token(self) -> None:
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        conn.request("POST", "/v1/live-board/audio?stem=s&offset=0", body=b"x")
        self.assertEqual(conn.getresponse().status, 401)
        conn.close()

    def test_audio_window_round_trip(self) -> None:
        self.enable()
        with mock.patch("transcription_queue.core.make_provider") as make, \
                mock.patch.object(companion, "ask", return_value=STATE):
            make.return_value.transcribe.return_value = {"phrases": [phrase(1, 3, 1, "甲")]}
            status, payload = self.request(
                "POST", "/v1/live-board/audio?stem=20261209_101500&offset=0&title=%E5%A4%8D%E7%9B%98",
                body=wav(1.0))
        self.assertEqual(status, 200, payload)
        self.assertEqual(payload["status"], "updated")
        self.assertEqual(payload["lines"], 1)
        self.assertTrue(Path(payload["companion"]).is_file())

    def test_bad_offset_and_stem(self) -> None:
        self.enable()
        status, payload = self.request("POST", "/v1/live-board/audio?stem=s&offset=abc", body=wav(0.1))
        self.assertEqual((status, payload), (400, {"error": "invalid_offset"}))
        status, payload = self.request("POST", "/v1/live-board/audio?stem=..%2Fx&offset=0", body=wav(0.1))
        self.assertEqual((status, payload), (400, {"error": "invalid_stem"}))

    def test_screen_needs_its_own_switch(self) -> None:
        self.enable()
        status, payload = self.request("POST", "/v1/live-board/screen?stem=s&at=0", body=b"\xff\xd8\xffx")
        self.assertEqual((status, payload), (409, {"error": "screen_watch_disabled"}))
        self.enable(screen_watch=True)
        with mock.patch.object(companion, "ask", return_value="第 2 页：预算"):
            status, payload = self.request("POST", "/v1/live-board/screen?stem=s&at=5", body=b"\xff\xd8\xffx")
        self.assertEqual((status, payload), (200, {"status": "noted", "pages": 1}))


if __name__ == "__main__":
    unittest.main()
