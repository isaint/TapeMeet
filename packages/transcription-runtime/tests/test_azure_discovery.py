"""Unit tests for Azure CLI (Entra ID / AAD) discovery, 4-bucket classification,
gateway model bucketing, config patch generation, and control API routes.

All subscription IDs, account names, endpoints, and user names are fictional.
"""

from __future__ import annotations

import json
import unittest

from transcription_queue import azure_discovery as ad

DEMO_SUB_1 = "00000000-0000-0000-0000-000000000001"
DEMO_SUB_2 = "00000000-0000-0000-0000-000000000002"
DEMO_TENANT = "00000000-0000-0000-0000-000000000099"


class AzureCliStatusTests(unittest.TestCase):
    def test_not_installed(self) -> None:
        status = ad.check_cli_status(az_exists=False)
        self.assertFalse(status["installed"])
        self.assertFalse(status["loggedIn"])
        self.assertEqual(status["subscriptions"], [])

    def test_not_logged_in(self) -> None:
        def runner(args: list[str], timeout: float) -> tuple[int, bytes, bytes]:
            return (1, b"", b"Please run 'az login' to setup account.\n")

        status = ad.check_cli_status(az_exists=True, runner=runner)
        self.assertTrue(status["installed"])
        self.assertFalse(status["loggedIn"])
        self.assertIn("az login", status["message"])

    def test_logged_in_filters_disabled_and_orders_default_first(self) -> None:
        show_json = json.dumps({
            "id": DEMO_SUB_1,
            "name": "Contoso AI Dev",
            "tenantId": DEMO_TENANT,
            "isDefault": True,
            "state": "Enabled",
            "user": {"name": "alex@contoso.com"},
        }).encode()
        list_json = json.dumps([
            {"id": DEMO_SUB_2, "name": "Contoso AI Prod", "tenantId": DEMO_TENANT,
             "isDefault": False, "state": "Enabled", "user": {"name": "alex@contoso.com"}},
            {"id": DEMO_SUB_1, "name": "Contoso AI Dev", "tenantId": DEMO_TENANT,
             "isDefault": True, "state": "Enabled", "user": {"name": "alex@contoso.com"}},
            {"id": "00000000-0000-0000-0000-000000000003", "name": "Disabled Sub",
             "tenantId": DEMO_TENANT, "isDefault": False, "state": "Disabled"},
        ]).encode()

        def runner(args: list[str], timeout: float) -> tuple[int, bytes, bytes]:
            if args[:2] == ["account", "show"]:
                return (0, show_json, b"")
            if args[:2] == ["account", "list"]:
                return (0, list_json, b"")
            return (1, b"", b"unexpected")

        status = ad.check_cli_status(az_exists=True, runner=runner)
        self.assertTrue(status["loggedIn"])
        self.assertEqual(status["current"]["id"], DEMO_SUB_1)
        self.assertEqual([s["id"] for s in status["subscriptions"]], [DEMO_SUB_1, DEMO_SUB_2])


class AzureResourceDiscoveryTests(unittest.TestCase):
    def test_parallel_discovery_and_four_bucket_classification(self) -> None:
        accounts = {
            "value": [
                {
                    "id": f"/subscriptions/{DEMO_SUB_1}/resourceGroups/rg-ai/providers/Microsoft.CognitiveServices/accounts/demo-foundry",
                    "name": "demo-foundry",
                    "kind": "AIServices",
                    "location": "swedencentral",
                    "properties": {
                        "endpoint": "https://demo-foundry.cognitiveservices.azure.com/",
                        "customSubDomainName": "demo-foundry",
                    },
                },
                {
                    "id": f"/subscriptions/{DEMO_SUB_1}/resourceGroups/rg-ai/providers/Microsoft.CognitiveServices/accounts/demo-speech",
                    "name": "demo-speech",
                    "kind": "SpeechServices",
                    "location": "eastus",
                    "properties": {
                        "endpoint": "https://demo-speech.cognitiveservices.azure.com/",
                        "customSubDomainName": "demo-speech",
                    },
                },
                {
                    "id": f"/subscriptions/{DEMO_SUB_1}/resourceGroups/rg-ai/providers/Microsoft.CognitiveServices/accounts/demo-openai",
                    "name": "demo-openai",
                    "kind": "OpenAI",
                    "location": "eastus2",
                    "properties": {
                        "endpoint": "https://demo-openai.openai.azure.com/",
                        "customSubDomainName": "demo-openai",
                    },
                },
            ]
        }
        foundry_deps = {
            "value": [
                {
                    "name": "claude-sonnet-5-5",
                    "properties": {
                        "provisioningState": "Succeeded",
                        "model": {"name": "claude-sonnet-5-5", "format": "Anthropic"},
                        "capabilities": {"chatCompletion": "true", "vision": "true"},
                    },
                },
                {
                    "name": "mai-transcribe-2-streaming",
                    "properties": {
                        "provisioningState": "Succeeded",
                        "model": {"name": "mai-transcribe-2-streaming", "format": "Microsoft"},
                    },
                },
                {
                    "name": "text-embedding-3-large",
                    "properties": {
                        "provisioningState": "Succeeded",
                        "model": {"name": "text-embedding-3-large", "format": "OpenAI"},
                        "capabilities": {"embeddings": "true"},
                    },
                },
                {
                    "name": "deepseek-r1",
                    "properties": {
                        "provisioningState": "Succeeded",
                        "model": {"name": "DeepSeek-R1", "format": "DeepSeek"},
                    },
                },
            ]
        }
        openai_deps = {
            "value": [
                {
                    "name": "gpt-5.4-mini",
                    "properties": {
                        "provisioningState": "Succeeded",
                        "model": {"name": "gpt-5.4-mini", "format": "OpenAI"},
                    },
                },
                {
                    "name": "gpt-4o-transcribe-diarize",
                    "properties": {
                        "provisioningState": "Succeeded",
                        "model": {"name": "gpt-4o-transcribe-diarize", "format": "OpenAI"},
                    },
                },
                {
                    "name": "gpt-realtime-whisper",
                    "properties": {
                        "provisioningState": "Succeeded",
                        "model": {"name": "gpt-realtime-whisper", "format": "OpenAI"},
                    },
                },
            ]
        }

        def fetcher(url: str, headers: dict[str, str], timeout: float) -> tuple[int, bytes]:
            self.assertEqual(headers.get("Authorization"), "Bearer fake-token")
            if "/accounts/demo-foundry/deployments" in url:
                return (200, json.dumps(foundry_deps).encode())
            if "/accounts/demo-openai/deployments" in url:
                return (200, json.dumps(openai_deps).encode())
            if "/providers/Microsoft.CognitiveServices/accounts?" in url:
                return (200, json.dumps(accounts).encode())
            return (404, b"")

        cat = ad.discover_azure_resources(DEMO_SUB_1, arm_token="fake-token", fetcher=fetcher)
        self.assertEqual(cat["accountCount"], 3)
        self.assertEqual(cat["deploymentCount"], 7)

        self.assertEqual(cat["speechStreaming"][0]["wireFormat"], "mai_realtime")
        self.assertEqual(cat["speechStreaming"][0]["endpoint"], "https://demo-foundry.services.ai.azure.com")
        self.assertTrue(any(o["wireFormat"] == "openai_realtime" and o["model"] == "gpt-realtime-whisper"
                            for o in cat["speechStreaming"]))
        self.assertTrue(any(o["wireFormat"] == "speech_universal_v2" and o["accountName"] == "demo-speech"
                            for o in cat["speechStreaming"]))

        self.assertTrue(any(o["wireFormat"] == "fast_transcription" and o["accountName"] == "demo-speech"
                            for o in cat["fastTranscription"]))
        self.assertTrue(any(o["wireFormat"] == "openai_audio" and o["model"] == "gpt-4o-transcribe-diarize"
                            for o in cat["fastTranscription"]))

        text_models = {o["model"]: o for o in cat["aiText"]}
        self.assertEqual(text_models["claude-sonnet-5-5"]["wireFormat"], "anthropic")
        self.assertEqual(text_models["gpt-5.4-mini"]["wireFormat"], "openai")
        self.assertEqual(text_models["deepseek-r1"]["wireFormat"], "openai")
        self.assertNotIn("text-embedding-3-large", text_models)

        vision_models = {o["model"] for o in cat["aiVision"]}
        self.assertIn("claude-sonnet-5-5", vision_models)
        self.assertIn("gpt-5.4-mini", vision_models)
        self.assertNotIn("deepseek-r1", vision_models)

    def test_classify_gateway_models(self) -> None:
        cat = ad.classify_gateway_models(
            "https://gw.contoso.example/v1",
            [
                "claude-sonnet-5-5",
                "gpt-5.4-mini",
                "MAI-Transcribe-2-Streaming",
                "gpt-realtime-whisper",
                "mai-transcribe-2.5",
                "whisper-1",
                "text-embedding-3-large",
                "tts-1",
            ],
        )
        self.assertEqual(cat["speechStreaming"][0]["model"], "MAI-Transcribe-2-Streaming")
        self.assertEqual(cat["fastTranscription"][0]["model"], "mai-transcribe-2.5")
        self.assertTrue(any(o["model"] == "claude-sonnet-5-5" and o["wireFormat"] == "anthropic"
                            for o in cat["aiText"]))
        self.assertFalse(any(o["model"] == "text-embedding-3-large" for o in cat["aiText"]))
        self.assertFalse(any(o["model"] == "tts-1" for o in cat["aiText"]))

    def test_build_config_patch_azure_and_gateway(self) -> None:
        az_patch = ad.build_config_patch_from_roles(
            mode="azure",
            subscription_id=DEMO_SUB_1,
            roles={
                "speechStreaming": {
                    "endpoint": "https://demo-speech.cognitiveservices.azure.com",
                    "model": "azure-speech-universal-v2",
                    "wireFormat": "speech_universal_v2",
                },
                "fastTranscription": {
                    "endpoint": "https://demo-speech.cognitiveservices.azure.com",
                    "model": "MAI-Transcribe-2.5",
                    "wireFormat": "fast_transcription",
                },
                "aiText": {
                    "endpoint": "https://demo-foundry.cognitiveservices.azure.com",
                    "model": "claude-sonnet-5-5",
                    "wireFormat": "anthropic",
                },
            },
        )
        self.assertEqual(az_patch["provider"], "azure_speech")
        self.assertEqual(az_patch["azure_speech"]["auth_mode"], "aad")
        self.assertIn(DEMO_SUB_1, az_patch["azure_speech"]["token_command"])
        self.assertEqual(
            az_patch["ai_draft"]["endpoint"],
            "https://demo-foundry.cognitiveservices.azure.com/anthropic/v1/messages",
        )

        gw_patch = ad.build_config_patch_from_roles(
            mode="gateway",
            gateway_endpoint="https://gw.contoso.example/",
            roles={
                "fastTranscription": {
                    "endpoint": "https://gw.contoso.example",
                    "model": "mai-transcribe-2.5",
                    "wireFormat": "fast_transcription",
                },
                "aiText": {
                    "endpoint": "https://gw.contoso.example",
                    "model": "gpt-5.4-mini",
                    "wireFormat": "openai",
                },
            },
        )
        self.assertEqual(gw_patch["provider"], "azure_speech")
        self.assertEqual(gw_patch["azure_speech"]["api_path"], "/v1/audio/fast-transcriptions")
        self.assertEqual(gw_patch["azure_speech"]["auth_mode"], "api_key")
        self.assertEqual(gw_patch["ai_draft"]["endpoint"], "https://gw.contoso.example/v1/chat/completions")

        # Standard Fast Transcription 2024-11-15 emits api_version=2024-11-15
        std_patch = ad.build_config_patch_from_roles(
            mode="azure",
            subscription_id=DEMO_SUB_1,
            roles={
                "fastTranscription": {
                    "endpoint": "https://demo-speech-std.cognitiveservices.azure.com",
                    "model": "azure-speech-fast",
                    "wireFormat": "fast_transcription_standard",
                },
            },
        )
        self.assertEqual(std_patch["provider"], "azure_speech")
        self.assertEqual(std_patch["azure_speech"]["api_version"], "2024-11-15")
        self.assertNotIn("model", std_patch["azure_speech"])

    def test_shared_parity_fixture_matches_macos_rules(self) -> None:
        from pathlib import Path

        fixture_path = Path(__file__).resolve().parents[3] / "tests" / "fixtures" / "azure_discovery_parity.json"
        fixture = json.loads(fixture_path.read_text(encoding="utf-8"))
        sub_id = fixture["subscriptionId"]
        accounts_bytes = json.dumps(fixture["accounts"]).encode("utf-8")
        dep_bytes = {k: json.dumps(v).encode("utf-8") for k, v in fixture["deployments"].items()}
        expected = fixture["expected"]

        def fetcher(url: str, headers: dict[str, str], timeout: float) -> tuple[int, bytes]:
            if "/providers/Microsoft.CognitiveServices/accounts?" in url:
                return (200, accounts_bytes)
            for acc_name, body in dep_bytes.items():
                if f"/accounts/{acc_name}/deployments" in url:
                    return (200, body)
            return (200, b'{"value": []}')

        cat = ad.discover_azure_resources(sub_id, arm_token="parity-token", fetcher=fetcher)

        # 1. Account eligibility & Translator auto-discovery
        self.assertEqual(cat["translatorEndpoint"], expected["translatorEndpoint"])
        self.assertEqual([a["name"] for a in cat["skippedAccounts"]], expected["skippedAccountNames"])

        # 2. Speech Streaming taxonomy (no false native Speech for nospeech/nosubdomain, and no gpt-realtime-mini)
        absent = set(expected["speechStreamingAbsentAccounts"])
        for opt in cat["speechStreaming"]:
            if opt["wireFormat"] == "speech_universal_v2":
                self.assertNotIn(opt["accountName"], absent)
        self.assertFalse(any(o["accountName"] == "demo-speech-nosubdomain" for o in cat["speechStreaming"]))
        self.assertFalse(any(o["model"] == "gpt-realtime-mini" for o in cat["speechStreaming"]))
        self.assertEqual(cat["speechStreaming"][0]["model"], "mai-transcribe-2-streaming")
        self.assertEqual(cat["speechStreaming"][0]["wireFormat"], "mai_realtime")
        self.assertTrue(any(o["model"] == "gpt-realtime-whisper" and o["wireFormat"] == "openai_realtime"
                            for o in cat["speechStreaming"]))
        self.assertTrue(any(o["wireFormat"] == "speech_universal_v2" and o["accountName"] == "demo-foundry-speech"
                            for o in cat["speechStreaming"]))
        self.assertTrue(any(o["wireFormat"] == "speech_universal_v2" and o["accountName"] == "demo-speech-std"
                            for o in cat["speechStreaming"]))

        # 3. Fast Transcription taxonomy
        self.assertTrue(any(o["accountName"] == "demo-foundry-speech" and o["wireFormat"] == "fast_transcription"
                            and o["supportsDiarization"] is True for o in cat["fastTranscription"]))
        self.assertTrue(any(o["accountName"] == "demo-speech-std" and o["wireFormat"] == "fast_transcription_standard"
                            and o["supportsDiarization"] is True for o in cat["fastTranscription"]))
        self.assertFalse(any(o["accountName"] == "demo-foundry-nospeech" and o["wireFormat"] == "fast_transcription"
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
