"""Connection discovery (Azure CLI / gateway) — parity with the macOS
``AzureResourceDiscovery``. All data here is synthetic (Contoso)."""

import http.client
import json
import shutil
import unittest
import uuid
from pathlib import Path
from unittest import mock

from transcription_queue import azure_discovery as ad
from transcription_queue.control_api import start_control_server
from transcription_queue.core import PermanentError, QueueDB, normalized_config
from tests._scratch import scratch_dir
from tests.test_control_api import _write_config

ROOT = Path(__file__).resolve().parents[1]
SCRATCH = scratch_dir(ROOT / ".test-scratch")

SUB = "00000000-0000-0000-0000-00000000c0de"
SUB2 = "00000000-0000-0000-0000-00000000beef"


def fake_runner(calls=None, logged_in=True):
    def run(args, timeout):
        if calls is not None:
            calls.append(args)
        if args[:2] == ["account", "show"]:
            if not logged_in:
                return 1, "", "Please run 'az login' to setup account."
            return 0, json.dumps({"id": SUB, "name": "Contoso Dev", "tenantId": "t",
                                  "user": {"name": "user@contoso.example"}, "isDefault": True}), ""
        if args[:2] == ["account", "list"]:
            return 0, json.dumps([
                {"id": SUB2, "name": "Contoso Prod", "state": "Enabled", "isDefault": False},
                {"id": SUB, "name": "Contoso Dev", "state": "Enabled", "isDefault": True},
                {"id": "00000000-0000-0000-0000-0000000dead0", "name": "Old", "state": "Disabled"},
            ]), ""
        if args[:2] == ["account", "get-access-token"]:
            return 0, json.dumps({"accessToken": "arm-token"}), ""
        if args[:2] == ["account", "set"]:
            return 0, "", ""
        return 1, "", "unexpected"
    return run


ACCOUNTS = {"value": [
    {"id": f"/subscriptions/{SUB}/resourceGroups/rg-ai/providers/Microsoft.CognitiveServices/accounts/contoso-ai",
     "name": "contoso-ai", "kind": "AIServices", "location": "eastus2",
     "properties": {"endpoint": "https://contoso-ai.cognitiveservices.azure.com/",
                    "customSubDomainName": "contoso-ai"}},
    {"id": f"/subscriptions/{SUB}/resourceGroups/rg-speech/providers/Microsoft.CognitiveServices/accounts/contoso-speech",
     "name": "contoso-speech", "kind": "SpeechServices", "location": "westus2",
     "properties": {"endpoint": "https://westus2.api.cognitive.microsoft.com/",
                    "customSubDomainName": "contoso-speech"}},
]}
DEPLOYMENTS = {"value": [
    {"name": "claude-sonnet-5", "properties": {"model": {"name": "claude-sonnet-5", "format": "Anthropic"},
                                               "provisioningState": "Succeeded"}},
    {"name": "chat", "properties": {"model": {"name": "gpt-5.4", "format": "OpenAI"}}},
    {"name": "gpt-4o-transcribe-diarize", "properties": {"model": {"name": "gpt-4o-transcribe-diarize"}}},
    {"name": "text-embedding-3-large", "properties": {"model": {"name": "text-embedding-3-large"}}},
    {"name": "broken", "properties": {"model": {"name": "gpt-5"}, "provisioningState": "Failed"}},
]}


def fake_fetcher(seen=None):
    def fetch(url, token):
        if seen is not None:
            seen.append(url)
        assert token == "arm-token"
        if url.endswith("/deployments?api-version=2024-10-01"):
            return (200, DEPLOYMENTS) if "contoso-ai" in url else (404, None)
        return 200, ACCOUNTS
    return fetch


class ClassificationTests(unittest.TestCase):
    def test_model_buckets_match_mac(self):
        self.assertEqual(ad.classify_model("mai-transcribe-2.5-streaming"), [("speechStreaming", "maiRealtime", 5)])
        self.assertEqual(ad.classify_model("gpt-realtime-whisper")[0][:2], ("speechStreaming", "openaiRealtime"))
        self.assertEqual(ad.classify_model("mai-transcribe-2.5"), [("fastTranscription", "fastTranscription", 8)])
        self.assertEqual(ad.classify_model("gpt-4o-transcribe-diarize"), [("fastTranscription", "openaiAudio", 18)])
        self.assertEqual(ad.classify_model("text-embedding-3-large"), [])
        self.assertEqual(ad.classify_model("gpt-image-1"), [])
        claude = ad.classify_model("claude-sonnet-5")
        self.assertEqual([(b, w) for b, w, _ in claude], [("aiText", "anthropic"), ("aiVision", "anthropic")])
        self.assertEqual(ad.classify_model("o3-mini"), [("aiText", "openai", 38)])  # text-only, mini tier
        self.assertEqual(ad.classify_model("deployment-x", "x", "OpenAI")[0][:2], ("aiText", "openai"))
        # Smaller tiers rank after the full model; batch-only deployments are not interactive.
        self.assertLess(ad.classify_model("gpt-5.4")[0][2], ad.classify_model("gpt-5.4-mini")[0][2])
        self.assertEqual(ad.classify_model("gpt-5.4-mini-batch", "gpt-5.4-mini"), [])

    def test_batch_sku_deployments_are_dropped(self):
        deps = ad.parse_deployments({"value": [
            {"name": "chat", "sku": {"name": "GlobalStandard"}, "properties": {"model": {"name": "gpt-5.4"}}},
            {"name": "nightly", "sku": {"name": "GlobalBatch"}, "properties": {"model": {"name": "gpt-5.4"}}},
        ]})
        self.assertEqual([d["name"] for d in deps], ["chat"])

    def test_gateway_catalogue_sorts_and_flags_windows_support(self):
        cat = ad.classify_gateway("https://gw.contoso.example/v1/", [
            "gpt-5.4", "claude-sonnet-5", "mai-transcribe-2.5-streaming", "mai-transcribe-2.5", "whisper-1",
            "text-embedding-3-small"])
        self.assertEqual(cat["aiText"][0]["model"], "claude-sonnet-5")
        self.assertEqual(cat["aiText"][0]["endpoint"], "https://gw.contoso.example")
        self.assertEqual(cat["fastTranscription"][0]["model"], "mai-transcribe-2.5")
        # Gateway streaming is listed for parity but Windows captions need Azure Speech.
        self.assertFalse(cat["speechStreaming"][0]["supportedOnWindows"])
        self.assertIsNone(cat["recommended"]["speechStreaming"])
        self.assertEqual(cat["deploymentCount"], 6)

    def test_gateway_base_normalises_pasted_urls(self):
        self.assertEqual(ad.gateway_base("gw.contoso.example/v1/chat/completions"), "https://gw.contoso.example")
        self.assertEqual(ad.gateway_base("https://gw.contoso.example/openai/v1"), "https://gw.contoso.example")
        self.assertEqual(ad.gateway_base(""), "")


class AzureDiscoveryTests(unittest.TestCase):
    def test_subscriptions_default_first_and_disabled_hidden(self):
        st = ad.cli_subscriptions(fake_runner())
        self.assertTrue(st["loggedIn"])
        self.assertEqual([s["name"] for s in st["subscriptions"]], ["Contoso Dev", "Contoso Prod"])
        self.assertEqual(st["current"]["user"], "user@contoso.example")

    def test_not_logged_in_and_missing_cli(self):
        self.assertFalse(ad.cli_subscriptions(fake_runner(logged_in=False))["loggedIn"])
        st = ad.cli_subscriptions(lambda a, t: (127, "", "not found"))
        self.assertFalse(st["installed"])

    def test_set_subscription_validates_and_switches(self):
        calls = []
        with mock.patch.object(ad.AADTokenSource, "reset_cache") as reset:
            ad.set_subscription(SUB2, fake_runner(calls))
        self.assertIn(["account", "set", "--subscription", SUB2], calls)
        reset.assert_called_once()
        with self.assertRaises(PermanentError):
            ad.set_subscription("x; rm -rf", fake_runner())

    def test_discover_classifies_resources_and_deployments(self):
        seen = []
        cat = ad.discover_azure(SUB, fake_runner(), fake_fetcher(seen))
        self.assertEqual(cat["accountCount"], 2)
        self.assertEqual(cat["deploymentCount"], 4)  # failed deployment dropped
        # Regional endpoint is replaced by the custom sub-domain (AAD needs it).
        speech = {o["accountName"]: o for o in cat["speechStreaming"]}
        self.assertEqual(speech["contoso-speech"]["endpoint"], "https://contoso-speech.cognitiveservices.azure.com")
        self.assertEqual(speech["contoso-speech"]["location"], "westus2")
        self.assertEqual(cat["recommended"]["speechStreaming"], speech["contoso-speech"]["id"])
        self.assertEqual(cat["aiText"][0]["model"], "claude-sonnet-5")
        self.assertTrue(cat["aiText"][0]["visionCapable"])
        self.assertIn("chat", [o["model"] for o in cat["aiVision"]])
        self.assertEqual(cat["fastTranscription"][0]["wireFormat"], "fastTranscription")
        self.assertIn("gpt-4o-transcribe-diarize", [o["model"] for o in cat["fastTranscription"]])
        # SpeechServices accounts host no deployments, so only one deployments call.
        self.assertEqual(sum(1 for u in seen if "/deployments" in u), 1)

    def test_discover_reports_missing_reader_role(self):
        with self.assertRaises(PermanentError) as ctx:
            ad.discover_azure(SUB, fake_runner(), lambda u, t: (403, None))
        self.assertIn("Reader", str(ctx.exception))

    def test_discover_follows_arm_nextlink_and_classifies_deployed_mai_models(self):
        page2_acc = f"{ad.ARM_BASE}/subscriptions/{SUB}/providers/Microsoft.CognitiveServices/accounts?api-version={ad.ARM_API_VERSION}&$skiptoken=p2"
        page2_dep = f"{ad.ARM_BASE}/subscriptions/{SUB}/resourceGroups/rg/providers/Microsoft.CognitiveServices/accounts/demo-east/deployments?api-version={ad.ARM_API_VERSION}&$skiptoken=d2"

        def paged_fetcher(url, token):
            self.assertTrue(url.startswith(ad.ARM_BASE + "/"))
            if url == page2_acc:
                return 200, {
                    "value": [{
                        "id": f"/subscriptions/{SUB}/resourceGroups/rg/providers/Microsoft.CognitiveServices/accounts/demo-east",
                        "name": "demo-east", "kind": "AIServices", "location": "eastus2",
                        "properties": {
                            "endpoint": "https://demo-east.cognitiveservices.azure.com/",
                            "customSubDomainName": "demo-east",
                            "endpoints": {
                                "Azure MAI Realtime API v1.0": "https://demo-east.services.ai.azure.com/",
                                "Speech Services Speech to Text": "https://demo-east.cognitiveservices.azure.com/",
                                "Token": "https://demo-east.cognitiveservices.azure.com/",
                            },
                        },
                    }],
                    "nextLink": "https://evil.example/hijack",
                }
            if "/providers/Microsoft.CognitiveServices/accounts?" in url:
                return 200, {
                    "value": [{
                        "id": f"/subscriptions/{SUB}/resourceGroups/rg/providers/Microsoft.CognitiveServices/accounts/demo-sweden",
                        "name": "demo-sweden", "kind": "AIServices", "location": "swedencentral",
                        "properties": {
                            "endpoint": "https://demo-sweden.cognitiveservices.azure.com/",
                            "customSubDomainName": "demo-sweden",
                            "endpoints": {
                                "Azure MAI Realtime API v1.0": "https://demo-sweden.services.ai.azure.com/",
                                "Speech Services Speech to Text": "https://demo-sweden.cognitiveservices.azure.com/",
                                "Token": "https://demo-sweden.cognitiveservices.azure.com/",
                            },
                        },
                    }],
                    "nextLink": page2_acc,
                }
            if url == page2_dep:
                return 200, {
                    "value": [
                        {
                            "name": "MAI-Transcribe-2-Streaming",
                            "sku": {"name": "GlobalStandard"},
                            "properties": {
                                "provisioningState": "Succeeded",
                                "model": {"name": "MAI-Transcribe-2-Streaming", "format": "Microsoft"},
                                "capabilities": {"audio": "true", "chatCompletion": "false", "realtimeTranscription": "true"},
                            },
                        },
                        {
                            "name": "gpt-4o-transcribe",
                            "sku": {"name": "GlobalStandard"},
                            "properties": {
                                "provisioningState": "Succeeded",
                                "model": {"name": "gpt-4o-transcribe", "format": "OpenAI"},
                                "capabilities": {"audio": "true", "audioTranscriptions": "true", "realtime": "true", "chatCompletion": "false"},
                            },
                        },
                    ],
                }
            if "/accounts/demo-east/deployments" in url:
                return 200, {
                    "value": [{
                        "name": "MAI-Thinking-1",
                        "sku": {"name": "GlobalStandard"},
                        "properties": {
                            "provisioningState": "Succeeded",
                            "model": {"name": "MAI-Thinking-1", "format": "Microsoft"},
                            "capabilities": {"chatCompletion": "true"},
                        },
                    }],
                    "nextLink": page2_dep,
                }
            return 200, {"value": []}

        cat = ad.discover_azure(SUB, fake_runner(), paged_fetcher)
        self.assertEqual(cat["accountCount"], 2)
        mai_east = [o for o in cat["speechStreaming"] if o["accountName"] == "demo-east" and o["wireFormat"] == "maiRealtime"]
        self.assertEqual(len(mai_east), 1)
        self.assertEqual(mai_east[0]["model"], "MAI-Transcribe-2-Streaming")
        # demo-sweden has no MAI-Transcribe-2-Streaming deployment, so it must NOT synthesize a broken maiRealtime entry
        mai_sweden = [o for o in cat["speechStreaming"] if o["accountName"] == "demo-sweden" and o["wireFormat"] == "maiRealtime"]
        self.assertEqual(len(mai_sweden), 0)
        self.assertTrue(any(o["accountName"] == "demo-sweden" and o["wireFormat"] == "speechUniversalV2" for o in cat["speechStreaming"]))
        self.assertIn("MAI-Thinking-1", [o["model"] for o in cat["aiText"]])
        self.assertIn("gpt-4o-transcribe", [o["model"] for o in cat["fastTranscription"]])


class SelectionUpdateTests(unittest.TestCase):
    def setUp(self):
        self.cat = ad.discover_azure(SUB, fake_runner(), fake_fetcher())

    def pick(self, bucket, **match):
        return next(o for o in self.cat[bucket] if all(o[k] == v for k, v in match.items()))

    def test_azure_selection_uses_entra_tokens(self):
        update, keyed = ad.selection_update("azure", {
            "speechStreaming": self.pick("speechStreaming", accountName="contoso-speech"),
            "fastTranscription": self.pick("fastTranscription", accountName="contoso-ai", wireFormat="fastTranscription"),
            "aiText": self.pick("aiText", model="claude-sonnet-5"),
        })
        self.assertEqual(keyed, [])
        speech = update["azure_speech"]
        self.assertEqual(update["provider"], "azure_speech")
        self.assertEqual(speech["endpoint"], "https://contoso-ai.cognitiveservices.azure.com")
        self.assertEqual(speech["api_path"], "/speechtotext/transcriptions:transcribe")
        self.assertEqual(speech["model"], "MAI-Transcribe-2.5")
        self.assertEqual(speech["auth_mode"], "aad")
        # Captions come from a different resource: only the token host/region move.
        self.assertEqual(speech["token_endpoint"], "https://contoso-speech.cognitiveservices.azure.com")
        self.assertEqual(speech["region"], "westus2")
        self.assertEqual(update["ai_draft"]["endpoint"],
                         "https://contoso-ai.cognitiveservices.azure.com/anthropic/v1/messages")
        self.assertTrue(update["ai_draft"]["enabled"])

    def test_azure_openai_audio_goes_to_aoai_provider(self):
        update, _ = ad.selection_update("azure", {
            "fastTranscription": self.pick("fastTranscription", model="gpt-4o-transcribe-diarize"),
            "aiText": self.pick("aiText", model="chat")})
        self.assertEqual(update["provider"], "aoai_transcription")
        self.assertEqual(update["aoai_transcription"]["deployment"], "gpt-4o-transcribe-diarize")
        self.assertEqual(update["ai_draft"]["endpoint"],
                         "https://contoso-ai.cognitiveservices.azure.com/openai/v1/chat/completions")

    def test_azure_speech_provider_sends_mai_enhanced_mode_when_direct(self):
        from transcription_queue import core

        captured = {}

        def fake_request(url, headers, body, timeout):
            captured["url"] = url
            captured["headers"] = headers
            captured["body"] = body.decode("utf-8", errors="replace")
            return {"combinedPhrases": [{"text": "ok"}], "phrases": [{"text": "ok", "speaker": 0}]}

        tmp = SCRATCH / f"mai_{uuid.uuid4().hex}.wav"
        tmp.parent.mkdir(parents=True, exist_ok=True)
        tmp.write_bytes(b"RIFF\x24\x00\x00\x00WAVEfmt ")
        try:
            provider = core.AzureSpeechProvider({
                "endpoint": "https://contoso-ai.cognitiveservices.azure.com",
                "api_path": "/speechtotext/transcriptions:transcribe",
                "model": "MAI-Transcribe-2.5",
                "auth_mode": "aad",
                "diarization": True,
                "max_speakers": 8,
            })
            with mock.patch.object(core, "auth_headers", return_value={"Authorization": "Bearer t"}), \
                 mock.patch.object(core, "request_json", side_effect=fake_request):
                provider.transcribe(tmp)
        finally:
            tmp.unlink(missing_ok=True)

        self.assertIn("MAI-Transcribe-2.5", captured["body"])
        self.assertIn('"enhancedMode"', captured["body"])
        self.assertNotIn('name="model"', captured["body"])
        self.assertNotIn('"locales"', captured["body"])
        self.assertNotIn('"maxSpeakers"', captured["body"])

    def test_openai_transcription_fields_handles_diarize_and_gpt_transcribe(self):
        from transcription_queue import core

        diarize = core.openai_transcription_fields({
            "model": "gpt-4o-transcribe-diarize",
            "prompt": "Fabric, Azure",
        })
        self.assertEqual(diarize["response_format"], "diarized_json")
        self.assertEqual(diarize["chunking_strategy"], "auto")
        self.assertNotIn("prompt", diarize)

        gpt_tr = core.openai_transcription_fields({
            "model": "gpt-4o-transcribe",
            "response_format": "verbose_json",
            "prompt": "Fabric, Azure",
        })
        self.assertEqual(gpt_tr["response_format"], "json")
        self.assertEqual(gpt_tr["prompt"], "Fabric, Azure")
        self.assertNotIn("chunking_strategy", gpt_tr)

        whisper = core.openai_transcription_fields({
            "model": "whisper-1",
            "prompt": "Fabric",
        })
        self.assertEqual(whisper["response_format"], "verbose_json")
        self.assertEqual(whisper["prompt"], "Fabric")

    def test_normalized_config_allows_aad_ai_draft_without_key_service(self):
        from transcription_queue import core

        root = SCRATCH / f"cfg_{uuid.uuid4().hex}"
        root.mkdir(parents=True, exist_ok=True)
        try:
            cfg = root / "config.json"
            cfg.write_text(json.dumps({
                "state_dir": str(root / "state"),
                "vault_root": str(root / "out"),
                "intake": {"local": str(root / "in"), "mobile": str(root / "mob")},
                "provider": "azure_speech",
                "azure_speech": {"endpoint": "https://contoso.cognitiveservices.azure.com", "auth_mode": "aad"},
                "ai_draft": {
                    "enabled": True, "provider": "litellm", "auth_mode": "aad",
                    "endpoint": "https://contoso.cognitiveservices.azure.com/openai/v1/chat/completions",
                    "model": "gpt-5.4",
                },
            }), encoding="utf-8")
            norm = core.normalized_config(cfg)
            self.assertEqual(norm["ai_draft"]["auth_mode"], "aad")
        finally:
            shutil.rmtree(root, ignore_errors=True)

    def test_gateway_selection_marks_keyed_providers(self):
        cat = ad.classify_gateway("https://gw.contoso.example", ["mai-transcribe-2.5", "whisper-1", "gpt-5.4"])
        update, keyed = ad.selection_update("gateway", {
            "fastTranscription": cat["fastTranscription"][0], "aiText": cat["aiText"][0]})
        self.assertEqual(update["azure_speech"]["api_path"], "/v1/audio/fast-transcriptions")
        self.assertEqual(update["azure_speech"]["model"], "mai-transcribe-2.5")
        self.assertEqual(update["ai_draft"]["endpoint"], "https://gw.contoso.example/v1/chat/completions")
        self.assertEqual(keyed, ["azure_speech", "ai_draft"])
        whisper = next(o for o in cat["fastTranscription"] if o["model"] == "whisper-1")
        update, keyed = ad.selection_update("gateway", {"fastTranscription": whisper})
        self.assertEqual(update["litellm_speech"]["endpoint"], "https://gw.contoso.example/v1/audio/transcriptions")
        self.assertEqual(keyed, ["litellm_speech"])

    def test_rejects_unsupported_or_hostile_options(self):
        cat = ad.classify_gateway("https://gw.contoso.example", ["mai-transcribe-2.5-streaming"])
        with self.assertRaises(ValueError):
            ad.selection_update("gateway", {"speechStreaming": cat["speechStreaming"][0]})
        bad = dict(self.pick("aiText", model="chat"), endpoint="http://evil.example")
        with self.assertRaises(ValueError):
            ad.selection_update("azure", {"aiText": bad})
        with self.assertRaises(ValueError):
            ad.selection_update("azure", {"bogus": None})
        with self.assertRaises(ValueError):
            ad.selection_update("azure", {})

    def test_classify_local_models(self):
        cat = ad.classify_local(
            asr_endpoint="127.0.0.1:8000/v1",
            asr_models=["mlx-community/whisper-large-v3-turbo", "Qwen/Qwen3-ASR-1.7B", "FunAudioLLM/SenseVoiceSmall"],
            llm_endpoint="localhost:11434/api/tags",
            llm_models=["qwen3:14b", "qwen2.5vl:7b", "deepseek-r1:14b", "nomic-embed-text:latest", "llava:13b"],
            custom_asr_model="whisper-custom-local",
        )
        fast_models = [o["model"] for o in cat["fastTranscription"]]
        self.assertEqual(fast_models[0], "Qwen/Qwen3-ASR-1.7B")
        self.assertIn("FunAudioLLM/SenseVoiceSmall", fast_models)
        self.assertIn("mlx-community/whisper-large-v3-turbo", fast_models)
        self.assertIn("whisper-custom-local", fast_models)
        self.assertEqual(cat["fastTranscription"][0]["endpoint"], "http://127.0.0.1:8000")

        text_models = [o["model"] for o in cat["aiText"]]
        self.assertEqual(text_models[0], "qwen3:14b")
        self.assertIn("deepseek-r1:14b", text_models)
        self.assertNotIn("nomic-embed-text:latest", text_models)
        self.assertEqual([f["modelName"] for f in cat["filteredDeployments"]], ["nomic-embed-text:latest"])

        vision_models = [o["model"] for o in cat["aiVision"]]
        self.assertIn("qwen2.5vl:7b", vision_models)
        self.assertIn("llava:13b", vision_models)
        self.assertNotIn("qwen3:14b", vision_models)


class ConnectionRouteTests(unittest.TestCase):
    def setUp(self):
        self.root = SCRATCH / uuid.uuid4().hex
        self.root.mkdir(parents=True)
        self.config_path = _write_config(self.root)
        self.config = normalized_config(self.config_path)
        self.db_path = Path(self.config["state_dir"]) / "queue.sqlite3"
        QueueDB(self.db_path).close()
        self.writes = []
        self.enterContext(mock.patch("transcription_queue.control_api.write_keychain_key",
                                     side_effect=lambda s, k: self.writes.append((s.get("key_service"), k))))
        self.enterContext(mock.patch("transcription_queue.control_api.keychain_key_status",
                                     return_value={"present": False}))
        self.enterContext(mock.patch.object(ad, "default_runner", fake_runner()))
        self.enterContext(mock.patch.object(ad, "default_fetcher", fake_fetcher()))
        self.server, self.thread = start_control_server(self.config, self.db_path, config_path=self.config_path)
        self.port = self.server.server_address[1]
        self.token = Path(self.config["control_api"]["token_file"]).read_text(encoding="utf-8")

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)
        shutil.rmtree(self.root, ignore_errors=True)

    def request(self, method, path, body=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        conn.request(method, path, body=None if body is None else json.dumps(body),
                     headers={"Authorization": f"Bearer {self.token}", "Content-Type": "application/json"})
        response = conn.getresponse()
        payload = json.loads(response.read().decode("utf-8"))
        conn.close()
        return response.status, payload

    def test_discover_then_apply_azure_round_trip(self):
        status, subs = self.request("GET", "/v1/azure/subscriptions")
        self.assertEqual(status, 200)
        self.assertEqual(len(subs["subscriptions"]), 2)
        status, cat = self.request("POST", "/v1/azure/discover", {"subscriptionId": SUB})
        self.assertEqual(status, 200, cat)
        rec = {b: next(o for o in cat[b] if o["id"] == cat["recommended"][b]) for b in
               ("speechStreaming", "fastTranscription", "aiText")}
        status, body = self.request("POST", "/v1/connection/apply", {"scope": "azure", "selections": rec})
        self.assertEqual(status, 200, body)
        saved = json.loads(self.config_path.read_text(encoding="utf-8"))
        self.assertEqual(saved["provider"], "azure_speech")
        self.assertEqual(saved["azure_speech"]["auth_mode"], "aad")
        self.assertEqual(saved["azure_speech"]["region"], "westus2")
        self.assertEqual(saved["ai_draft"]["model"], "claude-sonnet-5")
        self.assertEqual(self.writes, [])
        # Hot-reloaded into the running server.
        self.assertEqual(self.server.config["ai_draft"]["model"], "claude-sonnet-5")
        self.assertNotIn("token_command", json.dumps(body["config"]))

    def test_gateway_apply_writes_key_to_each_provider(self):
        cat = ad.classify_gateway("https://gw.contoso.example", ["mai-transcribe-2.5", "gpt-5.4"])
        status, body = self.request("POST", "/v1/connection/apply", {
            "scope": "gateway", "key": "synthetic-key",
            "selections": {"fastTranscription": cat["fastTranscription"][0], "aiText": cat["aiText"][0]}})
        self.assertEqual(status, 200, body)
        self.assertEqual(sorted(body["keysWritten"]), ["ai_draft", "azure_speech"])
        self.assertEqual(len(self.writes), 2)
        self.assertNotIn("synthetic-key", json.dumps(body))

    def test_apply_rejects_bad_payload(self):
        status, body = self.request("POST", "/v1/connection/apply", {"scope": "azure", "selections": {}})
        self.assertEqual(status, 400)
        status, _ = self.request("POST", "/v1/azure/subscription", {"subscriptionId": "nope"})
        self.assertEqual(status, 409)


class SharedParityFixtureTests(unittest.TestCase):
    def test_shared_parity_fixture_matches_macos_rules(self) -> None:
        fixture_path = Path(__file__).resolve().parents[3] / "tests" / "fixtures" / "azure_discovery_parity.json"
        fixture = json.loads(fixture_path.read_text(encoding="utf-8"))
        sub_id = fixture["subscriptionId"]
        expected = fixture["expected"]

        def fetcher(url: str, token: str):
            if "/providers/Microsoft.CognitiveServices/accounts?" in url:
                return 200, fixture["accounts"]
            for acc_name, body in fixture["deployments"].items():
                if f"/accounts/{acc_name}/deployments" in url:
                    return 200, body
            return 200, {"value": []}

        cat = ad.discover_azure(sub_id, runner=fake_runner(), fetcher=fetcher)

        # 1. Account eligibility & Translator auto-discovery
        self.assertEqual(cat["translatorEndpoint"], expected["translatorEndpoint"])
        self.assertEqual([a["name"] for a in cat["skippedAccounts"]], expected["skippedAccountNames"])

        # 2. Speech Streaming taxonomy (no false native Speech for nospeech/nosubdomain, and no gpt-realtime-mini)
        absent = set(expected["speechStreamingAbsentAccounts"])
        for opt in cat["speechStreaming"]:
            if opt["wireFormat"] == "speechUniversalV2":
                self.assertNotIn(opt["accountName"], absent)
        self.assertFalse(any(o["accountName"] == "demo-speech-nosubdomain" for o in cat["speechStreaming"]))
        self.assertFalse(any(o["model"] == "gpt-realtime-mini" for o in cat["speechStreaming"]))
        self.assertTrue(any(o["model"] == "mai-transcribe-2-streaming" and o["wireFormat"] == "maiRealtime"
                            for o in cat["speechStreaming"]))
        self.assertTrue(any(o["model"] == "gpt-realtime-whisper" and o["wireFormat"] == "openaiRealtime"
                            for o in cat["speechStreaming"]))
        self.assertTrue(any(o["wireFormat"] == "speechUniversalV2" and o["accountName"] == "demo-foundry-speech"
                            for o in cat["speechStreaming"]))
        self.assertTrue(any(o["wireFormat"] == "speechUniversalV2" and o["accountName"] == "demo-speech-std"
                            for o in cat["speechStreaming"]))

        # 3. Fast Transcription taxonomy + standard 2024-11-15 selection_update
        self.assertTrue(any(o["accountName"] == "demo-foundry-speech" and o["wireFormat"] == "fastTranscription"
                            and o["supportsDiarization"] is True for o in cat["fastTranscription"]))
        std_opt = next(o for o in cat["fastTranscription"]
                       if o["accountName"] == "demo-speech-std" and o["wireFormat"] == "fastTranscriptionStandard")
        self.assertTrue(std_opt["supportsDiarization"])
        std_update, _ = ad.selection_update("azure", {"fastTranscription": std_opt})
        self.assertEqual(std_update["azure_speech"]["api_version"], "2024-11-15")
        self.assertFalse(any(o["accountName"] == "demo-foundry-nospeech" and o["wireFormat"] == "fastTranscription"
                             for o in cat["fastTranscription"]))
        self.assertTrue(any(o["model"] == "gpt-4o-transcribe-diarize" and o["supportsDiarization"] is True
                            for o in cat["fastTranscription"]))
        self.assertTrue(any(o["model"] == "whisper-legacy" and o["supportsDiarization"] is False
                            for o in cat["fastTranscription"]))

        # 4. AI Text & Vision + custom Anthropic alias + privateOnly deprioritization
        self.assertEqual({o["model"] for o in cat["aiText"]}, set(expected["aiTextModels"]))
        self.assertEqual({o["model"] for o in cat["aiVision"]}, set(expected["aiVisionModels"]))

        custom_claude = next(o for o in cat["aiText"] if o["model"] == "my-prod-writer")
        self.assertEqual(custom_claude["wireFormat"], "anthropic")
        self.assertEqual(custom_claude["modelName"], "claude-sonnet-5-5")

        priv_gpt = next(o for o in cat["aiText"] if o["model"] == "gpt-5.5")
        self.assertTrue(priv_gpt["privateOnly"])
        self.assertGreater(priv_gpt["priority"], 100)

        # 5. Filtered deployment audit trail matches exact reasons
        actual_filtered = {f["deploymentName"]: f["reason"] for f in cat["filteredDeployments"]}
        self.assertEqual(actual_filtered, expected["filteredDeployments"])


if __name__ == "__main__":
    unittest.main()
