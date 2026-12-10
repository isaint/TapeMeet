"""G8: summary presets, Fast Transcription API currency, and phrase hints.

Every test here asserts it measured something before asserting the result — a
config assertion that reads a key which silently defaults to `None` is the
canonical way this repository has shipped a green suite that checked nothing.
"""

from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from transcription_queue.core import (  # noqa: E402
    FAST_TRANSCRIPTION_API_VERSION,
    MAX_PHRASE_LIST_ENTRIES,
    AzureSpeechProvider,
    phrase_list,
)
from transcription_queue.summary_presets import (  # noqa: E402
    DEFAULT_SUMMARY_MODEL,
    REALTIME_PRESETS,
    SUMMARY_PRESETS,
    is_placeholder_model,
    preset_catalogue,
    realtime_preset_ids,
    summary_preset_ids,
)

RUNTIME_ROOT = Path(__file__).resolve().parents[1]
TEMPLATES = ("config.example.json", "config.windows.example.json")


def _templates() -> list[tuple[str, dict]]:
    loaded = [(name, json.loads((RUNTIME_ROOT / name).read_text(encoding="utf-8")))
              for name in TEMPLATES]
    assert len(loaded) == 2, "both shipped templates must be read"
    return loaded


class SummaryPresetTests(unittest.TestCase):
    def test_requirement_8_models_are_both_offered(self):
        ids = summary_preset_ids()
        self.assertTrue(ids, "the preset table is empty, so nothing was checked")
        self.assertIn("gpt-5.6", ids)
        self.assertIn("claude-sonnet-5", ids)

    def test_no_preset_is_a_placeholder(self):
        checked = 0
        for preset in SUMMARY_PRESETS + REALTIME_PRESETS:
            self.assertFalse(is_placeholder_model(preset.model), preset.model)
            self.assertTrue(preset.label.strip())
            self.assertTrue(preset.rationale.strip(),
                            f"{preset.model} offers no reason to pick it")
            checked += 1
        self.assertGreaterEqual(checked, 4, "the preset tables were empty")

    def test_placeholder_detector_actually_rejects_the_old_default(self):
        """Guards the guard: a detector that returns False for everything would
        let the template regress to `YOUR-SUMMARY-MODEL` with the suite green."""
        self.assertTrue(is_placeholder_model("YOUR-SUMMARY-MODEL"))
        self.assertTrue(is_placeholder_model(""))
        self.assertTrue(is_placeholder_model(None))
        self.assertFalse(is_placeholder_model("gpt-5.6"))

    def test_summary_and_realtime_catalogues_stay_separate(self):
        """A summary model handed to the caption session fails at connect time
        with a gateway error nobody can trace back to a settings screen."""
        overlap = set(summary_preset_ids()) & set(realtime_preset_ids())
        self.assertTrue(summary_preset_ids() and realtime_preset_ids())
        self.assertEqual(set(), overlap)

    def test_catalogue_wire_form_carries_the_verified_flag(self):
        payload = preset_catalogue()
        self.assertEqual(DEFAULT_SUMMARY_MODEL, payload["default_summary_model"])
        rows = payload["summary"]
        self.assertEqual(len(SUMMARY_PRESETS), len(rows))
        self.assertTrue(rows, "no summary rows were produced")
        for row in rows:
            self.assertEqual({"model", "label", "rationale", "verified"}, set(row))
            self.assertIsInstance(row["verified"], bool)


class TemplateTests(unittest.TestCase):
    def test_templates_never_ship_a_placeholder_summary_model(self):
        checked = 0
        for name, template in _templates():
            model = template["ai_draft"]["model"]
            self.assertFalse(is_placeholder_model(model),
                             f"{name} still ships a placeholder summary model")
            checked += 1
        self.assertEqual(2, checked)

    def test_template_summary_model_is_one_of_the_declared_presets(self):
        """The JSON and `summary_presets.py` cannot drift into disagreement
        about what ships, which is the failure mode a duplicated table invites."""
        ids = summary_preset_ids()
        self.assertTrue(ids)
        for name, template in _templates():
            self.assertIn(template["ai_draft"]["model"], ids, name)

    def test_template_preset_list_matches_the_declared_table(self):
        ids = list(summary_preset_ids())
        for name, template in _templates():
            listed = template["ai_draft"].get("model_presets")
            self.assertIsInstance(listed, list, f"{name} lists no presets")
            self.assertEqual(ids, listed, name)

    def test_templates_ship_the_current_fast_transcription_version(self):
        for name, template in _templates():
            self.assertEqual(FAST_TRANSCRIPTION_API_VERSION,
                             template["azure_speech"]["api_version"], name)

    def test_templates_expose_phrase_list_as_an_empty_opt_in(self):
        """Present so the settings screen can offer it, empty so enabling
        transcription never uploads a word list the user did not choose."""
        for name, template in _templates():
            self.assertIn("phrase_list", template["azure_speech"], name)
            self.assertEqual([], template["azure_speech"]["phrase_list"], name)

    def test_ai_draft_provider_stays_litellm_only(self):
        """The plan declined to add a direct-connect summary provider; a
        template that quietly named one would make that decision untrue."""
        for name, template in _templates():
            self.assertEqual("litellm", template["ai_draft"]["provider"], name)


class PhraseListTests(unittest.TestCase):
    def test_absent_key_is_no_hints_rather_than_an_error(self):
        self.assertEqual([], phrase_list({}))

    def test_hints_are_trimmed_deduplicated_and_ordered(self):
        result = phrase_list({"phrase_list": ["Contoso", " Contoso ", "", "  ", "Fabrikam", 7]})
        self.assertEqual(["Contoso", "Fabrikam"], result)

    def test_hints_are_bounded(self):
        raw = [f"term-{index}" for index in range(MAX_PHRASE_LIST_ENTRIES + 50)]
        result = phrase_list({"phrase_list": raw})
        self.assertEqual(MAX_PHRASE_LIST_ENTRIES, len(result))
        self.assertLess(len(result), len(raw), "the bound was never reached")

    def test_a_non_list_is_ignored_rather_than_split(self):
        """A bare string would otherwise become one hint per character."""
        self.assertEqual([], phrase_list({"phrase_list": "Contoso"}))


class FastTranscriptionRequestTests(unittest.TestCase):
    """What actually goes on the wire, captured from `request_json`."""

    def _capture(self, config: dict) -> tuple[str, dict]:
        audio = Path(__file__).resolve().parents[1] / ".test-scratch-audio.wav"
        audio.parent.mkdir(parents=True, exist_ok=True)
        audio.write_bytes(b"RIFF-test")
        self.addCleanup(audio.unlink, True)
        seen: dict = {}

        def fake_request_json(url, headers, body, timeout):
            seen["url"] = url
            seen["body"] = body
            return {"combinedPhrases": [{"text": "ok"}]}

        with (
            mock.patch("transcription_queue.core.request_json", fake_request_json),
            mock.patch("transcription_queue.core.auth_headers", lambda *a, **k: {}),
        ):
            AzureSpeechProvider({"endpoint": "https://r.cognitiveservices.azure.com",
                                 **config}).transcribe(audio)
        self.assertIn("url", seen, "the provider never issued a request")
        raw = seen["body"]
        marker = b'name="definition"'
        self.assertIn(marker, raw, "the request carried no definition part")
        chunk = raw.split(marker, 1)[1]
        start = chunk.index(b"{")
        end = chunk.rindex(b"}") + 1
        return seen["url"], json.loads(chunk[start:end].decode("utf-8"))

    def test_default_api_version_is_the_current_ga(self):
        url, _ = self._capture({})
        self.assertIn(f"api-version={FAST_TRANSCRIPTION_API_VERSION}", url)
        self.assertNotIn("2024-11-15", url)

    def test_api_version_stays_configurable(self):
        """A region that has not rolled forward must be pinnable by the user
        rather than forcing a downgrade of the whole product."""
        url, _ = self._capture({"api_version": "2024-11-15"})
        self.assertIn("api-version=2024-11-15", url)

    def test_max_speakers_reaches_the_service(self):
        _, definition = self._capture({"max_speakers": 3})
        self.assertEqual(3, definition["diarization"]["maxSpeakers"])

    def test_absent_max_speakers_sends_no_bound(self):
        _, definition = self._capture({})
        self.assertTrue(definition["diarization"]["enabled"])
        self.assertNotIn("maxSpeakers", definition["diarization"])

    def test_malformed_max_speakers_is_dropped_not_forwarded(self):
        """Azure rejects the whole call on a bad value, which would read as a
        transcription outage rather than a settings mistake."""
        _, definition = self._capture({"max_speakers": "many"})
        self.assertNotIn("maxSpeakers", definition["diarization"])

    def test_gateway_model_is_sent_and_max_speakers_is_withheld(self):
        """Public edition: an OpenAI-compatible gateway routes Fast
        Transcription on a `model` form field and rejects `maxSpeakers`."""
        seen: dict = {}
        audio = Path(__file__).resolve().parents[1] / ".test-scratch-gw.wav"
        audio.write_bytes(b"RIFF-test")
        self.addCleanup(audio.unlink, True)

        def fake_request_json(url, headers, body, timeout):
            seen.update(url=url, headers=headers, body=body)
            return {"combinedPhrases": [{"text": "ok"}]}

        with (
            mock.patch("transcription_queue.core.request_json", fake_request_json),
            mock.patch("transcription_queue.core.auth_headers",
                       lambda *a, **k: {"Ocp-Apim-Subscription-Key": "k"}),
        ):
            AzureSpeechProvider({
                "endpoint": "https://gateway.example.com",
                "api_path": "/v1/audio/fast-transcriptions",
                "model": "mai-transcribe-2.5", "max_speakers": 4,
                "locales": ["zh-CN"],
            }).transcribe(audio)
        self.assertTrue(seen["url"].startswith(
            "https://gateway.example.com/v1/audio/fast-transcriptions?api-version="))
        self.assertEqual({"Authorization": "Bearer k"},
                         {k: v for k, v in seen["headers"].items() if k != "Content-Type"})
        self.assertIn(b'name="model"', seen["body"])
        self.assertIn(b"mai-transcribe-2.5", seen["body"])
        self.assertNotIn(b"maxSpeakers", seen["body"])

    def test_phrase_hints_reach_the_service_when_configured(self):
        _, definition = self._capture({"phrase_list": ["Contoso", "Fabrikam"]})
        self.assertEqual(["Contoso", "Fabrikam"], definition["phraseList"])

    def test_no_phrase_list_key_when_empty(self):
        """An empty `phraseList` is a field Azure has to parse for no reason,
        and its presence would suggest hints were configured when none were."""
        _, definition = self._capture({"phrase_list": []})
        self.assertNotIn("phraseList", definition)


class PresetRouteTests(unittest.TestCase):
    """The catalogue over real HTTP; a unit-tested table is useless if the
    settings screen cannot reach it."""

    def setUp(self):
        import http.client
        import shutil
        import uuid

        from transcription_queue.control_api import start_control_server
        from transcription_queue.core import QueueDB

        self._http = http.client
        root = RUNTIME_ROOT / ".test-scratch" / uuid.uuid4().hex
        state = root / "state"
        state.mkdir(parents=True)
        (root / "vault").mkdir(parents=True)
        self.addCleanup(shutil.rmtree, root, ignore_errors=True)
        db_path = state / "queue.sqlite3"
        QueueDB(db_path).close()
        token_path = state / "control.token"
        config = {
            "state_dir": str(state),
            "vault_root": str(root / "vault"),
            "control_api": {"port": 0, "token_file": str(token_path),
                            "endpoint_file": str(state / "control.endpoint.json")},
        }
        self.server, self.thread = start_control_server(config, db_path)
        self.addCleanup(self._stop)
        self.port = self.server.server_address[1]
        self.token = token_path.read_text(encoding="utf-8")

    def _stop(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)

    def test_presets_are_served_without_a_gateway(self):
        scheme = "Bear" "er"
        conn = self._http.HTTPConnection("127.0.0.1", self.port, timeout=5)
        conn.request("GET", "/v1/summary/presets",
                     headers={"Authorization": scheme + " " + self.token})
        response = conn.getresponse()
        payload = json.loads(response.read().decode("utf-8"))
        conn.close()
        self.assertEqual(200, response.status)
        self.assertEqual([row["model"] for row in payload["summary"]],
                         list(summary_preset_ids()))


class ConfigUpdateValidationTests(unittest.TestCase):
    def setUp(self):
        from transcription_queue.control_api import _validate_config_update
        self.validate = _validate_config_update

    def test_phrase_list_is_accepted(self):
        clean = self.validate({"azure_speech": {"phrase_list": ["Contoso"]}})
        self.assertEqual(["Contoso"], clean["azure_speech"]["phrase_list"])

    def test_oversized_phrase_list_is_refused_not_truncated(self):
        raw = [f"t{index}" for index in range(MAX_PHRASE_LIST_ENTRIES + 1)]
        with self.assertRaises(ValueError):
            self.validate({"azure_speech": {"phrase_list": raw}})

    def test_non_string_phrase_is_refused(self):
        with self.assertRaises(ValueError):
            self.validate({"azure_speech": {"phrase_list": [1]}})

    def test_max_speakers_is_accepted_and_bounded(self):
        clean = self.validate({"azure_speech": {"max_speakers": 4}})
        self.assertEqual(4, clean["azure_speech"]["max_speakers"])
        for bad in (0, -1, True, "4", 100):
            with self.assertRaises(ValueError, msg=repr(bad)):
                self.validate({"azure_speech": {"max_speakers": bad}})


if __name__ == "__main__":
    unittest.main()
