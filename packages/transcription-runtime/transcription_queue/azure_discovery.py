"""Azure CLI (Entra ID / AAD) resource & deployment discovery and 4-bucket
capability classification for TapeMeet (cross-platform parity with macOS
`AzureResourceDiscovery.swift`).

4-layer discovery & filtering architecture:
1. Account Eligibility Gate:
   - Requires ``customSubDomainName`` (or custom Azure host) for Entra ID tokens;
     accounts without one are recorded in ``skippedAccounts``.
   - Flags ``publicNetworkAccess == "Disabled"`` as ``privateOnly`` (deprioritized).
   - Inspects ``properties.endpoints`` keys to distinguish Speech Universal v2,
     Fast Transcription 2025-10-15 (MAI-Transcribe-2.5 enhanced) vs 2024-11-15
     (standard), and Azure Translator (``TextTranslation``).
2. 4-Gate Deployment Filtering Pipeline:
   - Gate 1: Lifecycle (``provisioningState``) + SKU (exclude ``*Batch*`` SKUs).
   - Gate 2: Hard task deny-list (embeddings, rerank, image-gen, video, OCR/doc,
     decision/moderation, TTS, legacy completions) evaluated BEFORE ARM
     ``capabilities`` so dirty ARM metadata cannot leak through.
   - Gate 3: Speech & Audio separation (pure streaming STT vs conversational
     realtime filtered out vs batch audio with explicit ``supportsDiarization``).
   - Gate 4: ARM ``capabilities`` gate (``chatCompletion == "false"`` rejected;
     ``chatCompletion == "true"`` admitted even for new Foundry vendors) +
     authoritative wire format (``anthropic`` vs ``openai``) + vision check.

Zero API keys are persisted in Azure CLI mode: every call uses short-lived
Entra ID access tokens minted by ``az account get-access-token``.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
import json
import os
import shutil
import subprocess
from typing import Any, Callable
import urllib.error
import urllib.parse
import urllib.request

ARM_BASE_URL = "https://management.azure.com"
ARM_API_VERSION = "2024-10-01"

CLIRunner = Callable[[list[str], float], tuple[int, bytes, bytes]]
HTTPFetcher = Callable[[str, dict[str, str], float], tuple[int, bytes]]

FILTER_REASON_LABELS = {
    "notReady": ("Disabled / Not Ready", "Disabled"),
    "batchSku": ("Batch SKU (async only)", "Batch SKU"),
    "excludedTask": ("Non-interactive (image/embed/rerank/OCR/TTS)", "Non-interactive"),
    "nonChatCapability": ("Not Chat Completions (Codex / Responses only)", "Non-Chat"),
    "conversationalRealtime": ("Conversational Realtime (not pure STT)", "Conv Realtime"),
    "unsupportedModel": ("Unrecognized interactive model", "Unsupported"),
}

_EXCLUDED_TASK_CATEGORIES: tuple[tuple[tuple[str, ...], str], ...] = (
    (("embedding", "embed-", "text-embedding", "ada-002", "bge-"), "Embedding model"),
    (("rerank",), "Rerank model"),
    (("dall-e", "dalle", "gpt-image", "mai-image", "flux", "stable-diffusion", "sdxl", "imagen"), "Image generation / editing model"),
    (("sora", "veo"), "Video generation model"),
    (("-ocr", "ocr-", "document-ai", "document-intelligence", "-parse-", "computer-vision"), "OCR / document parsing model"),
    (("decision", "moderation", "content-safety"), "Decision / content-safety model"),
    (("tts", "text-to-speech", "audio-preview", "gpt-4o-audio"), "TTS / audio-output model"),
    (("text-davinci", "davinci", "curie", "babbage"), "Legacy completion model"),
)

_CHAT_MODEL_PREFIXES = (
    "claude", "gpt-4", "gpt-5", "gpt-6", "gpt-3.5", "gpt-35", "gpt-oss",
    "o1", "o3", "o4",
    "deepseek", "kimi", "mistral", "ministral", "codestral", "pixtral",
    "phi-", "phi3", "phi4", "llama", "grok", "mai-thinking", "mai-ds", "mai-1", "mai-2",
    "gemini", "qwen", "glm-", "command-", "jamba", "cohere", "moonshot",
)

_KNOWN_CHAT_FORMATS = (
    "anthropic", "openai", "deepseek", "mistral", "meta", "xai",
    "moonshot", "cohere", "google", "fireworks",
)


def find_az_executable() -> str | None:
    """Locate the Azure CLI binary across Windows, macOS, and Linux."""
    candidates = ("az.cmd", "az.exe", "az") if os.name == "nt" else ("az",)
    for name in candidates:
        found = shutil.which(name)
        if found:
            return found
    for fallback in ("/opt/homebrew/bin/az", "/usr/local/bin/az", "/usr/bin/az"):
        if os.path.isfile(fallback) and os.access(fallback, os.X_OK):
            return fallback
    return None


def default_cli_runner(args: list[str], timeout: float = 20.0) -> tuple[int, bytes, bytes]:
    """Run ``az <args>`` without a shell and return ``(exit_code, stdout, stderr)``."""
    exe = find_az_executable()
    if not exe:
        return (-1, b"", b"Azure CLI (az) not installed")
    try:
        completed = subprocess.run(
            [exe, *args],
            capture_output=True,
            timeout=timeout,
            check=False,
        )
        return (completed.returncode, completed.stdout, completed.stderr)
    except FileNotFoundError:
        return (-1, b"", b"Azure CLI (az) not installed")
    except subprocess.TimeoutExpired:
        return (124, b"", b"Azure CLI command timed out")


def default_http_fetcher(url: str, headers: dict[str, str], timeout: float = 20.0) -> tuple[int, bytes]:
    """Read-only HTTP GET returning ``(status_code, body_bytes)``."""
    req = urllib.request.Request(url, headers=headers, method="GET")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return (int(getattr(resp, "status", 200)), resp.read())
    except urllib.error.HTTPError as exc:
        body = exc.read() if exc.fp else b""
        return (int(exc.code), body)


def _last_stderr_line(stderr: bytes, fallback: str) -> str:
    lines = [line.strip() for line in stderr.decode("utf-8", errors="replace").splitlines() if line.strip()]
    return lines[-1] if lines else fallback


def _parse_subscription(item: dict[str, Any]) -> dict[str, Any] | None:
    sub_id = str(item.get("id") or "").strip()
    if not sub_id:
        return None
    user_obj = item.get("user") if isinstance(item.get("user"), dict) else {}
    name = str(item.get("name") or "").strip()
    short_id = (sub_id[:8] + "...") if len(sub_id) > 8 else sub_id
    return {
        "id": sub_id,
        "name": name,
        "tenantId": str(item.get("tenantId") or ""),
        "userName": str(user_obj.get("name") or ""),
        "isDefault": bool(item.get("isDefault")),
        "state": str(item.get("state") or "Enabled"),
        "displayLabel": f"{name} ({short_id})" if name else sub_id,
    }


def check_cli_status(
    *,
    az_exists: bool | None = None,
    runner: CLIRunner = default_cli_runner,
) -> dict[str, Any]:
    """Check whether Azure CLI is installed and logged in, and return enabled subscriptions."""
    installed = (find_az_executable() is not None) if az_exists is None else az_exists
    if not installed:
        return {
            "installed": False,
            "loggedIn": False,
            "message": "Azure CLI (az) is not installed.",
            "current": None,
            "subscriptions": [],
        }

    code, stdout, stderr = runner(["account", "show", "-o", "json"], 15.0)
    if code in (-1, 127):
        return {
            "installed": False,
            "loggedIn": False,
            "message": "Azure CLI (az) is not installed.",
            "current": None,
            "subscriptions": [],
        }
    current = None
    if code == 0:
        try:
            raw = json.loads(stdout.decode("utf-8"))
            if isinstance(raw, dict):
                current = _parse_subscription(raw)
        except (ValueError, UnicodeDecodeError):
            current = None
    if current is None:
        return {
            "installed": True,
            "loggedIn": False,
            "message": _last_stderr_line(stderr, "Not logged in to Azure CLI (run `az login`)."),
            "current": None,
            "subscriptions": [],
        }

    list_code, list_out, _ = runner(["account", "list", "-o", "json"], 20.0)
    subs: list[dict[str, Any]] = []
    if list_code == 0:
        try:
            items = json.loads(list_out.decode("utf-8"))
            if isinstance(items, list):
                for entry in items:
                    if isinstance(entry, dict):
                        parsed = _parse_subscription(entry)
                        if parsed and parsed["state"].lower() == "enabled":
                            subs.append(parsed)
        except (ValueError, UnicodeDecodeError):
            pass
    if not any(s["id"] == current["id"] for s in subs):
        subs.insert(0, current)
    subs.sort(key=lambda s: (not s["isDefault"], s["name"].lower()))
    return {
        "installed": True,
        "loggedIn": True,
        "message": f"Logged in as {current['userName'] or current['name']}",
        "current": current,
        "subscriptions": subs,
    }


def get_arm_token(
    subscription_id: str | None = None,
    *,
    runner: CLIRunner = default_cli_runner,
) -> str:
    """Obtain a short-lived ARM access token via ``az account get-access-token``."""
    args = [
        "account", "get-access-token",
        "--resource", f"{ARM_BASE_URL}/",
        "-o", "json",
    ]
    if subscription_id and subscription_id.strip():
        args.extend(["--subscription", subscription_id.strip()])
    code, stdout, stderr = runner(args, 20.0)
    if code != 0:
        raise RuntimeError(_last_stderr_line(stderr, "Failed to obtain ARM access token."))
    try:
        payload = json.loads(stdout.decode("utf-8"))
    except (ValueError, UnicodeDecodeError) as exc:
        raise RuntimeError("Invalid JSON from az account get-access-token") from exc
    token = str(payload.get("accessToken") or "").strip()
    if not token:
        raise RuntimeError("Empty accessToken from az account get-access-token")
    return token


def _extract_resource_group(arm_id: str) -> str:
    parts = arm_id.strip("/").split("/")
    for idx, part in enumerate(parts):
        if part.lower() == "resourcegroups" and idx + 1 < len(parts):
            return parts[idx + 1]
    return ""


def normalize_resource_base(endpoint: str) -> str:
    """Strip trailing slashes and API path suffixes to obtain the resource root URL."""
    text = endpoint.strip()
    if not text:
        return ""
    if "://" not in text:
        text = "https://" + text
    text = text.rstrip("/")
    for suffix in ("/anthropic/v1/messages", "/openai/v1/chat/completions", "/openai/v1", "/v1"):
        if text.lower().endswith(suffix):
            text = text[: -len(suffix)]
            break
    return text


def _custom_subdomain(endpoint: str, fallback: str = "") -> str:
    if fallback.strip():
        return fallback.strip()
    host = (urllib.parse.urlparse(normalize_resource_base(endpoint)).hostname or "").lower()
    for suffix in (".cognitiveservices.azure.com", ".openai.azure.com", ".services.ai.azure.com"):
        if host.endswith(suffix):
            sub = host[: -len(suffix)]
            if sub:
                return sub
    return ""


def _canonical_endpoint(endpoint: str, custom_subdomain: str) -> str:
    sub = _custom_subdomain(endpoint, custom_subdomain)
    if not sub:
        return ""
    trimmed = normalize_resource_base(endpoint)
    if custom_subdomain.strip():
        if not trimmed or ".api.cognitive.microsoft.com" in trimmed.lower():
            return f"https://{custom_subdomain.strip()}.cognitiveservices.azure.com"
    return trimmed


def _parse_accounts(payload: bytes) -> list[dict[str, Any]]:
    data = json.loads(payload.decode("utf-8"))
    out: list[dict[str, Any]] = []
    for item in data.get("value") or []:
        if not isinstance(item, dict):
            continue
        arm_id = str(item.get("id") or "")
        name = str(item.get("name") or "")
        kind = str(item.get("kind") or "")
        location = str(item.get("location") or "")
        sku_obj = item.get("sku") if isinstance(item.get("sku"), dict) else {}
        props = item.get("properties") if isinstance(item.get("properties"), dict) else {}
        raw_ep = str(props.get("endpoint") or "")
        custom_sub = str(props.get("customSubDomainName") or "").strip()
        raw_endpoints = props.get("endpoints") if isinstance(props.get("endpoints"), dict) else {}
        endpoints = {str(k): str(v) for k, v in raw_endpoints.items() if isinstance(k, str)}
        pub_net = str(props.get("publicNetworkAccess") or "Enabled")
        if not name:
            continue
        has_sub = bool(_custom_subdomain(raw_ep, custom_sub))
        out.append({
            "id": arm_id,
            "name": name,
            "kind": kind,
            "location": location,
            "skuName": str(sku_obj.get("name") or ""),
            "resourceGroup": _extract_resource_group(arm_id),
            "endpoint": _canonical_endpoint(raw_ep, custom_sub) if has_sub else "",
            "customSubDomainName": custom_sub,
            "hasCustomSubdomain": has_sub,
            "endpoints": endpoints,
            "publicNetworkAccess": pub_net,
            "privateOnly": pub_net.strip().lower() == "disabled",
        })
    return out


def _parse_deployments(payload: bytes) -> list[dict[str, Any]]:
    """Parse ARM deployments (retaining non-ready deployments so classification reports them)."""
    data = json.loads(payload.decode("utf-8"))
    out: list[dict[str, Any]] = []
    for item in data.get("value") or []:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or "").strip()
        if not name:
            continue
        props = item.get("properties") if isinstance(item.get("properties"), dict) else {}
        model = props.get("model") if isinstance(props.get("model"), dict) else {}
        caps = props.get("capabilities") if isinstance(props.get("capabilities"), dict) else {}
        sku = item.get("sku") if isinstance(item.get("sku"), dict) else {}
        out.append({
            "name": name,
            "modelName": str(model.get("name") or name),
            "modelFormat": str(model.get("format") or ""),
            "modelVersion": str(model.get("version") or ""),
            "provisioningState": str(props.get("provisioningState") or "Succeeded"),
            "skuName": str(sku.get("name") or ""),
            "skuCapacity": int(sku.get("capacity") or 0),
            "capabilities": {str(k): str(v) for k, v in caps.items()},
        })
    return out


def _cap_flag(caps: dict[str, str], key: str) -> bool | None:
    target = key.lower()
    for k, v in caps.items():
        if k.lower() == target:
            low = str(v).strip().lower()
            if low == "true":
                return True
            if low == "false":
                return False
    return None


def _account_supports_speech_v2(acc: dict[str, Any]) -> bool:
    if not acc.get("hasCustomSubdomain") or not acc.get("endpoint"):
        return False
    kind = acc["kind"].lower()
    if kind not in ("speechservices", "aiservices", "cognitiveservices"):
        return False
    endpoints: dict[str, str] = acc.get("endpoints") or {}
    if not endpoints:
        return True
    keys = [k.lower() for k in endpoints.keys()]
    has_stt = any(k == "speech services speech to text" or "speech to text" in k for k in keys)
    if kind == "speechservices":
        return has_stt
    return has_stt and ("token" in keys)


def _account_fast_transcription_tier(acc: dict[str, Any]) -> str:
    """Return ``'enhanced2025'``, ``'standard2024'``, or ``'none'``."""
    if not acc.get("hasCustomSubdomain") or not acc.get("endpoint"):
        return "none"
    kind = acc["kind"].lower()
    if kind not in ("speechservices", "aiservices", "cognitiveservices"):
        return "none"
    endpoints: dict[str, str] = acc.get("endpoints") or {}
    if not endpoints:
        return "enhanced2025"
    keys = [k.lower() for k in endpoints.keys()]
    if any("speech to text 2025-10-15" in k for k in keys):
        return "enhanced2025"
    if any("speech to text 2024-11-15" in k or k == "speech services speech to text" for k in keys):
        return "standard2024"
    return "none"


def _account_supports_text_translation(acc: dict[str, Any]) -> bool:
    if not acc.get("hasCustomSubdomain") or not acc.get("endpoint"):
        return False
    kind = acc["kind"].lower()
    if kind == "texttranslation":
        return True
    if kind not in ("aiservices", "cognitiveservices"):
        return False
    endpoints: dict[str, str] = acc.get("endpoints") or {}
    return any(k.lower() == "texttranslation" for k in endpoints.keys())


def _excluded_task_reason(model_low: str, combined: str) -> str | None:
    for tokens, reason in _EXCLUDED_TASK_CATEGORIES:
        if any(tok in model_low or tok in combined for tok in tokens):
            return reason
    return None


def _is_mai_streaming(n: str) -> bool:
    return ("mai-transcribe" in n or "mai_transcribe" in n) and "stream" in n


def _is_pure_openai_realtime_stt(n: str) -> bool:
    if "gpt-live-transcribe" in n:
        return True
    return "realtime" in n and ("whisper" in n or "transcribe" in n)


def _is_fast_transcription_model(n: str) -> bool:
    if any(tok in n for tok in ("stream", "realtime", "live-transcribe")):
        return False
    return any(tok in n for tok in ("mai-transcribe", "mai_transcribe", "transcribe", "whisper"))


def _is_chat_or_reasoning_model(n: str, fmt: str) -> bool:
    if any(p in n for p in _CHAT_MODEL_PREFIXES):
        return True
    return any(f in fmt for f in _KNOWN_CHAT_FORMATS)


def _is_vision_capable(model_low: str, combined: str, fmt: str) -> bool:
    if "codex" in model_low or "codex" in combined:
        return False
    if "claude" in model_low or "claude" in combined or "anthropic" in fmt:
        return True
    if any(k in model_low for k in ("gpt-4o", "gpt-4.1", "gpt-4-1", "gpt-4-turbo", "gpt-4-vision", "gpt-5", "gpt-6")):
        return True
    if ("o3" in model_low and "o3-mini" not in model_low) or "o4-mini" in model_low:
        return True
    if "gemini" in model_low:
        return True
    if "llama-4-maverick" in model_low or "llama-4-scout" in model_low or ("llama" in model_low and "vision" in model_low):
        return True
    if "phi-4-multimodal" in model_low or ("phi" in model_low and ("vision" in model_low or "multimodal" in model_low)):
        return True
    if any(k in model_low for k in ("pixtral", "-vl", "grok-2-vision", "grok-4")):
        return True
    return False


def _text_priority(n: str, wf: str) -> int:
    if "claude-sonnet" in n:
        return 10
    if "claude-opus" in n:
        return 12
    if "gpt-6" in n:
        return 14
    if any(k in n for k in ("gpt-5.4", "gpt-5-4", "gpt-5.5")):
        return 15
    if "gpt-5" in n:
        return 18
    if any(k in n for k in ("gpt-4.1", "gpt-4-1", "gpt-4o")):
        return 20
    if "claude-haiku" in n:
        return 22
    if wf == "anthropic":
        return 24
    if any(k in n for k in ("deepseek", "kimi", "gemini", "grok")):
        return 28
    return 35


def _vision_priority(n: str, wf: str) -> int:
    if "claude-sonnet" in n:
        return 10
    if "gpt-6" in n:
        return 13
    if any(k in n for k in ("gpt-5.4", "gpt-5-4", "gpt-5.5")):
        return 14
    if any(k in n for k in ("gpt-4.1", "gpt-4-1", "gpt-4o")):
        return 18
    if "claude-opus" in n:
        return 20
    if "gpt-5" in n:
        return 22
    if "claude-haiku" in n:
        return 24
    if "gemini" in n or "grok-4" in n:
        return 26
    return 32


def _classify_deployment(dep: dict[str, Any]) -> tuple[list[dict[str, Any]], tuple[str, str] | None]:
    """Run the 4-gate deployment filter. Returns ``(matches, filtered_reason_tuple)``."""
    dep_name = dep["name"]
    model_name = dep.get("modelName") or dep_name
    fmt = (dep.get("modelFormat") or "").lower()
    sku_name = dep.get("skuName") or ""
    state = (dep.get("provisioningState") or "Succeeded").strip().lower()
    caps: dict[str, str] = dep.get("capabilities") or {}

    model_low = model_name.lower()
    combined = f"{model_name} {dep_name}".lower()

    # Gate 1: Lifecycle & Batch SKU
    if state and state not in ("succeeded", "accepted", "updating"):
        return ([], ("notReady", f"Provisioning state is {dep.get('provisioningState')}"))
    if "batch" in sku_name.lower():
        return ([], ("batchSku", f"SKU {sku_name} is async batch-only"))

    # Gate 2: Hard task deny-list (evaluated BEFORE capabilities)
    task_reason = _excluded_task_reason(model_low, combined)
    if task_reason:
        return ([], ("excludedTask", task_reason))

    # Gate 3: Speech & Audio deployments
    if _is_mai_streaming(combined):
        prio = 5 if ("2.5" in combined or "2-5" in combined) else 8
        return ([{
            "bucket": "speechStreaming",
            "wireFormat": "mai_realtime",
            "priority": prio,
            "group": "Deployed Streaming Models (MAI / OpenAI)",
            "tags": ["Low latency", "Intermediate captions", "Auto language"],
            "supportsDiarization": False,
        }], None)

    if _is_pure_openai_realtime_stt(combined):
        prio = 18 if "whisper" in combined else 22
        return ([{
            "bucket": "speechStreaming",
            "wireFormat": "openai_realtime",
            "priority": prio,
            "group": "Deployed Streaming Models (MAI / OpenAI)",
            "tags": ["Low latency", "Glossary prompt"],
            "supportsDiarization": False,
        }], None)

    if _cap_flag(caps, "realtime") is True or "realtime" in combined:
        return ([], ("conversationalRealtime", "Full-duplex conversational realtime model (not pure STT)"))

    if _cap_flag(caps, "audioTranscriptions") is True or _is_fast_transcription_model(combined):
        is_mai = "mai-transcribe" in combined or "mai_transcribe" in combined
        has_diarize = is_mai or ("diarize" in combined)
        if "mai-transcribe-2.5" in combined or "mai-transcribe-2-5" in combined:
            prio, group, tags = 8, "Enhanced Fast Transcription (Diarization)", ["Recommended", "Diarization", "Auto language"]
        elif is_mai:
            prio, group, tags = 14, "Enhanced Fast Transcription (Diarization)", ["Diarization"]
        elif "diarize" in combined:
            prio, group, tags = 18, "Audio Model Deployments (Diarization)", ["Diarization", "diarized_json"]
        elif "transcribe" in combined:
            prio, group, tags = 26, "Audio Model Deployments (No Diarization)", ["No diarization", "Text only"]
        else:
            prio, group, tags = 30, "Audio Model Deployments (No Diarization)", ["No diarization", "Text + timestamps"]
        return ([{
            "bucket": "fastTranscription",
            "wireFormat": "fast_transcription" if is_mai else "openai_audio",
            "priority": prio,
            "group": group,
            "tags": tags,
            "supportsDiarization": has_diarize,
        }], None)

    # Gate 4: ARM capabilities gate + WireFormat + Vision
    if _cap_flag(caps, "embeddings") is True:
        return ([], ("excludedTask", "Embedding model"))
    if (_cap_flag(caps, "imageGenerations") is True or _cap_flag(caps, "imageEdits") is True) and _cap_flag(caps, "chatCompletion") is not True:
        return ([], ("excludedTask", "Image generation / editing model"))
    if _cap_flag(caps, "chatCompletion") is False:
        detail = (
            "Responses API only (chatCompletion=false)"
            if _cap_flag(caps, "responses") is True
            else "ARM capabilities reports chatCompletion=false"
        )
        return ([], ("nonChatCapability", detail))

    chat_ok = (_cap_flag(caps, "chatCompletion") is True) or _is_chat_or_reasoning_model(combined, fmt)
    if not chat_ok:
        return ([], ("unsupportedModel", "Not a chat or reasoning model"))

    wf = "anthropic" if ("anthropic" in fmt or "claude" in model_low or "claude" in dep_name.lower()) else "openai"
    group = "Anthropic (Claude)" if wf == "anthropic" else "OpenAI / AI Foundry"
    text_tags = ["Anthropic Messages"] if wf == "anthropic" else ["Chat Completions"]
    matches: list[dict[str, Any]] = [{
        "bucket": "aiText",
        "wireFormat": wf,
        "priority": _text_priority(combined, wf),
        "group": group,
        "tags": text_tags,
        "supportsDiarization": None,
    }]

    vision_cap = (_cap_flag(caps, "vision") is True) or (_cap_flag(caps, "multimodal") is True)
    if vision_cap or _is_vision_capable(model_low, combined, fmt):
        matches.append({
            "bucket": "aiVision",
            "wireFormat": wf,
            "priority": _vision_priority(combined, wf),
            "group": group,
            "tags": ["Vision"] + text_tags,
            "supportsDiarization": None,
        })
    return (matches, None)


def _make_option(
    bucket: str,
    endpoint: str,
    model: str,
    wire_format: str,
    display_name: str,
    *,
    model_name: str = "",
    account_name: str = "",
    account_kind: str = "",
    location: str = "",
    detail: str = "",
    priority: int = 50,
    group: str = "",
    sku_name: str = "",
    tags: list[str] | None = None,
    supports_diarization: bool | None = None,
    private_only: bool = False,
) -> dict[str, Any]:
    return {
        "id": f"{bucket}|{wire_format}|{endpoint}|{model}",
        "bucket": bucket,
        "endpoint": endpoint,
        "model": model,
        "modelName": model_name or model,
        "wireFormat": wire_format,
        "displayName": display_name,
        "accountName": account_name,
        "accountKind": account_kind,
        "location": location,
        "detail": detail,
        "priority": priority,
        "group": group,
        "skuName": sku_name,
        "tags": list(tags or []),
        "supportsDiarization": supports_diarization,
        "privateOnly": private_only,
    }


def _sort_and_dedupe(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    seen: set[str] = set()
    unique: list[dict[str, Any]] = []
    for item in items:
        oid = item["id"]
        if oid not in seen:
            seen.add(oid)
            unique.append(item)
    unique.sort(key=lambda o: (o.get("priority", 50), o["displayName"].lower()))
    return unique


def _build_filtered_summary(filtered: list[dict[str, Any]], skipped: list[dict[str, Any]]) -> str:
    counts: dict[str, int] = {}
    for item in filtered:
        r = item["reason"]
        counts[r] = counts.get(r, 0) + 1
    parts: list[str] = []
    for key, (_, short_lbl) in FILTER_REASON_LABELS.items():
        if counts.get(key):
            parts.append(f"{short_lbl} {counts[key]}")
    if skipped:
        parts.append(f"Skipped accounts {len(skipped)}")
    return " · ".join(parts)


def classify_azure_resources(
    accounts: list[dict[str, Any]],
    deployments_by_account: dict[str, list[dict[str, Any]]],
    *,
    rbac_warnings: list[str] | None = None,
) -> dict[str, Any]:
    """Classify ARM Cognitive Services accounts & deployments into the 4 capability buckets."""
    speech_streaming: list[dict[str, Any]] = []
    fast_transcription: list[dict[str, Any]] = []
    ai_text: list[dict[str, Any]] = []
    ai_vision: list[dict[str, Any]] = []
    filtered_deployments: list[dict[str, Any]] = []
    skipped_accounts: list[dict[str, Any]] = []
    translator_candidates: list[tuple[int, str]] = []
    total_deployments = 0

    for acc in accounts:
        kind_low = acc["kind"].lower()
        relevant = kind_low in ("aiservices", "openai", "cognitiveservices", "speechservices", "texttranslation")
        has_sub = acc.get("hasCustomSubdomain")
        if has_sub is None:
            has_sub = bool(_custom_subdomain(acc.get("endpoint", ""), acc.get("customSubDomainName", "")))
            acc["hasCustomSubdomain"] = has_sub
        if not has_sub:
            if relevant:
                skipped_accounts.append({
                    "name": acc["name"],
                    "kind": acc["kind"],
                    "location": acc.get("location", ""),
                    "reason": "No customSubDomainName (required for Entra ID tokens)",
                })
            continue

        endpoint = acc.get("endpoint") or ""
        if not endpoint:
            continue
        acc_name = acc["name"]
        loc = acc.get("location") or ""
        sub = _custom_subdomain(endpoint, acc.get("customSubDomainName", ""))
        private_only = bool(acc.get("privateOnly"))
        priv_penalty = 100 if private_only else 0
        priv_tags = ["Private only"] if private_only else []

        # 0. Implicit Azure Translator endpoint discovery
        if _account_supports_text_translation(acc):
            t_prio = (10 if kind_low == "texttranslation" else 20) + priv_penalty
            translator_candidates.append((t_prio, endpoint))

        # 1. Native Speech Universal v2 (gated by properties.endpoints)
        if _account_supports_speech_v2(acc):
            speech_streaming.append(_make_option(
                "speechStreaming",
                endpoint,
                "azure-speech-v2",
                "speech_universal_v2",
                f"{acc_name} · Speech Universal v2 ({loc})" + (" · Private" if private_only else ""),
                account_name=acc_name,
                account_kind=acc["kind"],
                location=loc,
                detail=" · ".join([acc["kind"], loc, "No deployment", "Diarization"] + priv_tags),
                priority=(28 if kind_low == "speechservices" else 30) + priv_penalty,
                group="Azure Speech Native Service (No Deployment)",
                sku_name=acc.get("skuName", ""),
                tags=["No deployment", "Diarization", "Phrase list"] + priv_tags,
                supports_diarization=True,
                private_only=private_only,
            ))

        # 2. Native Fast Transcription (2025-10-15 enhanced vs 2024-11-15 standard)
        tier = _account_fast_transcription_tier(acc)
        if tier == "enhanced2025":
            fast_transcription.append(_make_option(
                "fastTranscription",
                endpoint,
                "MAI-Transcribe-2.5",
                "fast_transcription",
                f"{acc_name} · MAI-Transcribe-2.5 ({loc})" + (" · Private" if private_only else ""),
                account_name=acc_name,
                account_kind=acc["kind"],
                location=loc,
                detail=" · ".join([acc["kind"], loc, "Enhanced 2025-10-15", "Diarization"] + priv_tags),
                priority=(10 if kind_low == "aiservices" else 12) + priv_penalty,
                group="Enhanced Fast Transcription (Diarization)",
                sku_name=acc.get("skuName", ""),
                tags=["Recommended", "Diarization", "Auto language"] + priv_tags,
                supports_diarization=True,
                private_only=private_only,
            ))
        elif tier == "standard2024":
            fast_transcription.append(_make_option(
                "fastTranscription",
                endpoint,
                "azure-speech-fast",
                "fast_transcription_standard",
                f"{acc_name} · Fast Transcription Standard ({loc})" + (" · Private" if private_only else ""),
                account_name=acc_name,
                account_kind=acc["kind"],
                location=loc,
                detail=" · ".join([acc["kind"], loc, "Standard 2024-11-15", "Diarization"] + priv_tags),
                priority=(16 if kind_low == "speechservices" else 18) + priv_penalty,
                group="Standard Fast Transcription (Diarization)",
                sku_name=acc.get("skuName", ""),
                tags=["Diarization", "Standard 2024-11-15"] + priv_tags,
                supports_diarization=True,
                private_only=private_only,
            ))

        # 3. Account model deployments
        deps = deployments_by_account.get(acc["id"], [])
        total_deployments += len(deps)
        for dep in deps:
            matches, filtered = _classify_deployment(dep)
            if filtered is not None:
                reason, detail = filtered
                filtered_deployments.append({
                    "deploymentName": dep["name"],
                    "modelName": dep.get("modelName") or dep["name"],
                    "modelFormat": dep.get("modelFormat") or "",
                    "skuName": dep.get("skuName") or "",
                    "accountName": acc_name,
                    "location": loc,
                    "reason": reason,
                    "reasonDetail": detail,
                })
                continue

            dep_name = dep["name"]
            model_name = dep.get("modelName") or dep_name
            sku_name = dep.get("skuName") or ""
            base_label = dep_name if dep_name.lower() == model_name.lower() else f"{dep_name} [{model_name}]"

            for m in matches:
                wf = m["wireFormat"]
                opt_ep = endpoint
                if wf == "mai_realtime" and sub:
                    opt_ep = f"https://{sub}.services.ai.azure.com"
                elif wf == "openai_realtime" and sub:
                    opt_ep = f"https://{sub}.openai.azure.com"

                meta_parts = [p for p in (acc_name, loc, sku_name) if p]
                if private_only:
                    meta_parts.append("Private")
                no_diar = " · No diarization" if m["supportsDiarization"] is False else ""
                disp = f"{base_label}{no_diar} ({' · '.join(meta_parts)})"
                tags = list(m["tags"]) + ([sku_name] if sku_name else []) + priv_tags
                opt = _make_option(
                    m["bucket"],
                    opt_ep,
                    dep_name,
                    wf,
                    disp,
                    model_name=model_name,
                    account_name=acc_name,
                    account_kind=acc["kind"],
                    location=loc,
                    detail=" · ".join([p for p in [acc["kind"], dep.get("modelFormat") or "", sku_name, *m["tags"], *priv_tags] if p]),
                    priority=m["priority"] + priv_penalty,
                    group=m["group"],
                    sku_name=sku_name,
                    tags=tags,
                    supports_diarization=m["supportsDiarization"],
                    private_only=private_only,
                )
                if m["bucket"] == "speechStreaming":
                    speech_streaming.append(opt)
                elif m["bucket"] == "fastTranscription":
                    fast_transcription.append(opt)
                elif m["bucket"] == "aiText":
                    ai_text.append(opt)
                elif m["bucket"] == "aiVision":
                    ai_vision.append(opt)

    translator_candidates.sort(key=lambda pair: (pair[0], pair[1]))
    translator_ep = translator_candidates[0][1] if translator_candidates else ""

    reason_order = {k: idx for idx, k in enumerate(FILTER_REASON_LABELS.keys())}
    filtered_deployments.sort(key=lambda item: (reason_order.get(item["reason"], 99), item["deploymentName"].lower()))

    return {
        "accountCount": len(accounts),
        "deploymentCount": total_deployments,
        "speechStreaming": _sort_and_dedupe(speech_streaming),
        "fastTranscription": _sort_and_dedupe(fast_transcription),
        "aiText": _sort_and_dedupe(ai_text),
        "aiVision": _sort_and_dedupe(ai_vision),
        "translatorEndpoint": translator_ep,
        "filteredDeployments": filtered_deployments,
        "filteredSummary": _build_filtered_summary(filtered_deployments, skipped_accounts),
        "skippedAccounts": skipped_accounts,
        "rbacWarnings": sorted(rbac_warnings or []),
    }


def discover_azure_resources(
    subscription_id: str,
    *,
    arm_token: str | None = None,
    runner: CLIRunner = default_cli_runner,
    fetcher: HTTPFetcher = default_http_fetcher,
) -> dict[str, Any]:
    """Discover Cognitive Services / AI Foundry / OpenAI / Speech accounts and
    deployments in parallel under ``subscription_id``."""
    sub = subscription_id.strip()
    if not sub:
        raise ValueError("subscriptionId is required")
    token = arm_token or get_arm_token(sub, runner=runner)
    headers = {"Authorization": f"Bearer {token}", "Accept": "application/json"}
    enc_sub = urllib.parse.quote(sub, safe="")
    accounts_url = (
        f"{ARM_BASE_URL}/subscriptions/{enc_sub}"
        f"/providers/Microsoft.CognitiveServices/accounts?api-version={ARM_API_VERSION}"
    )
    status, body = fetcher(accounts_url, headers, 20.0)
    if status == 403:
        raise RuntimeError(
            "Permission denied listing Cognitive Services accounts (HTTP 403). "
            "Ensure your Entra ID user has Reader permission on the subscription or resource group."
        )
    if status != 200:
        raise RuntimeError(f"ARM accounts query failed (HTTP {status})")
    accounts = _parse_accounts(body)

    deployable = [
        acc for acc in accounts
        if acc["kind"].lower() in ("aiservices", "openai", "cognitiveservices")
        and acc["hasCustomSubdomain"]
        and acc["resourceGroup"]
    ]
    deployments_by_account: dict[str, list[dict[str, Any]]] = {}
    rbac_warnings: list[str] = []

    def _fetch_one(acc: dict[str, Any]) -> tuple[str, list[dict[str, Any]], str | None]:
        rg = urllib.parse.quote(acc["resourceGroup"], safe="")
        name = urllib.parse.quote(acc["name"], safe="")
        url = (
            f"{ARM_BASE_URL}/subscriptions/{enc_sub}/resourceGroups/{rg}"
            f"/providers/Microsoft.CognitiveServices/accounts/{name}"
            f"/deployments?api-version={ARM_API_VERSION}"
        )
        code, dep_body = fetcher(url, headers, 20.0)
        if code == 403:
            return (
                acc["id"],
                [],
                f"Account '{acc['name']}' returned HTTP 403 listing deployments — grant Cognitive Services User / Reader role.",
            )
        if code != 200:
            return (acc["id"], [], None)
        try:
            return (acc["id"], _parse_deployments(dep_body), None)
        except (ValueError, UnicodeDecodeError):
            return (acc["id"], [], None)

    if deployable:
        with ThreadPoolExecutor(max_workers=min(8, len(deployable))) as pool:
            futures = [pool.submit(_fetch_one, acc) for acc in deployable]
            for fut in as_completed(futures):
                acc_id, deps, warn = fut.result()
                deployments_by_account[acc_id] = deps
                if warn:
                    rbac_warnings.append(warn)

    return classify_azure_resources(accounts, deployments_by_account, rbac_warnings=rbac_warnings)


def classify_gateway_models(endpoint: str, model_ids: list[str]) -> dict[str, Any]:
    """Classify OpenAI-compatible gateway ``/v1/models`` IDs into the 4 capability buckets."""
    base = normalize_resource_base(endpoint)
    speech_streaming: list[dict[str, Any]] = []
    fast_transcription: list[dict[str, Any]] = []
    ai_text: list[dict[str, Any]] = []
    ai_vision: list[dict[str, Any]] = []
    filtered_deployments: list[dict[str, Any]] = []

    seen: set[str] = set()
    for raw in model_ids:
        model = str(raw or "").strip()
        if not model or model in seen:
            continue
        seen.add(model)
        dep = {"name": model, "modelName": model, "modelFormat": "", "skuName": "", "provisioningState": "Succeeded", "capabilities": {}}
        matches, filtered = _classify_deployment(dep)
        if filtered is not None:
            reason, detail = filtered
            filtered_deployments.append({
                "deploymentName": model,
                "modelName": model,
                "modelFormat": "",
                "skuName": "",
                "accountName": "",
                "location": "",
                "reason": reason,
                "reasonDetail": detail,
            })
            continue
        for m in matches:
            no_diar = " (No diarization)" if m["supportsDiarization"] is False else ""
            opt = _make_option(
                m["bucket"],
                base,
                model,
                m["wireFormat"],
                model + no_diar,
                detail=" · ".join(["Gateway", *m["tags"]]),
                priority=m["priority"],
                group=m["group"],
                tags=m["tags"],
                supports_diarization=m["supportsDiarization"],
            )
            if m["bucket"] == "speechStreaming":
                speech_streaming.append(opt)
            elif m["bucket"] == "fastTranscription":
                fast_transcription.append(opt)
            elif m["bucket"] == "aiText":
                ai_text.append(opt)
            elif m["bucket"] == "aiVision":
                ai_vision.append(opt)

    return {
        "accountCount": 1 if base else 0,
        "deploymentCount": len(seen),
        "speechStreaming": _sort_and_dedupe(speech_streaming),
        "fastTranscription": _sort_and_dedupe(fast_transcription),
        "aiText": _sort_and_dedupe(ai_text),
        "aiVision": _sort_and_dedupe(ai_vision),
        "translatorEndpoint": "",
        "filteredDeployments": filtered_deployments,
        "filteredSummary": _build_filtered_summary(filtered_deployments, []),
        "skippedAccounts": [],
        "rbacWarnings": [],
    }


def _az_token_command(subscription_id: str) -> list[str]:
    cmd = [
        "az", "account", "get-access-token",
        "--resource", "https://cognitiveservices.azure.com",
        "--query", "accessToken",
        "-o", "tsv",
    ]
    if subscription_id.strip():
        cmd.extend(["--subscription", subscription_id.strip()])
    return cmd


def build_config_patch_from_roles(
    *,
    mode: str,
    subscription_id: str = "",
    gateway_endpoint: str = "",
    roles: dict[str, dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Build a ``PUT /v1/config`` whitelisted update dict from the 4-bucket role bindings."""
    norm_mode = (mode or "").strip().lower()
    if norm_mode not in ("azure", "gateway"):
        raise ValueError("mode must be 'azure' or 'gateway'")
    bindings = roles or {}
    patch: dict[str, Any] = {}

    if norm_mode == "azure":
        tok_cmd = _az_token_command(subscription_id)
        fast = bindings.get("fastTranscription") or {}
        stream = bindings.get("speechStreaming") or {}
        text = bindings.get("aiText") or {}

        fast_ep = normalize_resource_base(str(fast.get("endpoint") or ""))
        fast_wf = str(fast.get("wireFormat") or "fast_transcription")
        fast_model = str(fast.get("model") or "")

        stream_ep = normalize_resource_base(str(stream.get("endpoint") or ""))
        is_speech_fast = fast_wf in ("fast_transcription", "fast_transcription_standard")
        speech_ep = fast_ep if (is_speech_fast and fast_ep) else stream_ep

        if fast_wf == "openai_audio" and fast_ep:
            patch["provider"] = "aoai_transcription"
            patch["aoai_transcription"] = {
                "endpoint": fast_ep,
                "deployment": fast_model or "whisper",
                "model": fast_model or "whisper",
                "auth_mode": "aad",
                "token_command": tok_cmd,
            }
        elif speech_ep:
            patch["provider"] = "azure_speech"
            speech_sec: dict[str, Any] = {
                "endpoint": speech_ep,
                "api_path": "/speechtotext/transcriptions:transcribe",
                "auth_mode": "aad",
                "token_command": tok_cmd,
            }
            if fast_wf == "fast_transcription_standard":
                speech_sec["api_version"] = "2024-11-15"
            elif fast_model and fast_model.lower() not in ("azure-speech-universal-v2", "azure-speech-v2", "azure-speech-fast"):
                speech_sec["model"] = fast_model
            patch["azure_speech"] = speech_sec

        # Keep azure_speech wired for realtime captions even if fastTranscription uses OpenAI Audio
        if "azure_speech" not in patch and stream_ep:
            patch["azure_speech"] = {
                "endpoint": stream_ep,
                "api_path": "/speechtotext/transcriptions:transcribe",
                "auth_mode": "aad",
                "token_command": tok_cmd,
            }

        text_ep = normalize_resource_base(str(text.get("endpoint") or ""))
        text_model = str(text.get("model") or "")
        text_wf = str(text.get("wireFormat") or "openai")
        if text_ep and text_model:
            chat_ep = (
                f"{text_ep}/anthropic/v1/messages"
                if text_wf == "anthropic"
                else f"{text_ep}/openai/v1/chat/completions"
            )
            patch["ai_draft"] = {
                "enabled": True,
                "endpoint": chat_ep,
                "model": text_model,
                "auth_mode": "aad",
                "token_command": tok_cmd,
            }
    else:
        gw_base = normalize_resource_base(gateway_endpoint)
        if not gw_base:
            raise ValueError("gatewayEndpoint is required in gateway mode")
        fast = bindings.get("fastTranscription") or {}
        text = bindings.get("aiText") or {}
        fast_model = str(fast.get("model") or "")
        fast_wf = str(fast.get("wireFormat") or "fast_transcription")
        text_model = str(text.get("model") or "")
        text_wf = str(text.get("wireFormat") or "openai")

        if fast_wf in ("fast_transcription", "fast_transcription_standard") and fast_model:
            patch["provider"] = "azure_speech"
            patch["azure_speech"] = {
                "endpoint": gw_base,
                "api_path": "/v1/audio/fast-transcriptions",
                "model": fast_model,
                "auth_mode": "api_key",
                "key_service": "aimeetings-litellm-speech",
                "key_account": "default",
            }
        else:
            patch["provider"] = "litellm_speech"
        patch["litellm_speech"] = {
            "endpoint": f"{gw_base}/v1/audio/transcriptions",
            "model": fast_model or "whisper-1",
            "auth_mode": "api_key",
            "key_service": "aimeetings-litellm-speech",
            "key_account": "default",
        }
        if text_model:
            chat_ep = f"{gw_base}/v1/messages" if text_wf == "anthropic" else f"{gw_base}/v1/chat/completions"
            patch["ai_draft"] = {
                "enabled": True,
                "endpoint": chat_ep,
                "model": text_model,
                "auth_mode": "api_key",
                "key_service": "aimeetings-litellm-speech",
                "key_account": "default",
            }

    return patch
