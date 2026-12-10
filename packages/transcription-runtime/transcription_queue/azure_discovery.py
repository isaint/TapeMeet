"""Azure CLI (Entra ID / AAD) resource & deployment discovery and 4-bucket
capability classification for AIME (cross-platform parity with macOS
`AzureResourceDiscovery.swift`).

Capabilities are grouped into 4 orthogonal buckets:
- ``speechStreaming``   : Live streaming captions (Azure Speech Universal v2 /
                          MAI Realtime / OpenAI Realtime)
- ``fastTranscription`` : Post-meeting batch transcription & diarization
                          (Azure Speech Fast Transcription / OpenAI Audio)
- ``aiText``            : Meeting summaries, drafting, Q&A, translation
                          (Anthropic ``/anthropic/v1/messages`` or OpenAI
                          ``/openai/v1/chat/completions``)
- ``aiVision``          : Multimodal vision models (screen understanding)

Zero API keys are persisted in Azure CLI mode: every call uses short-lived
Entra ID access tokens minted by ``az account get-access-token``.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
import json
import os
import re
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

_SPEECH_STREAMING_HINTS = ("realtime", "transcribe-streaming", "-streaming", "gpt-live")
_AUDIO_TRANSCRIBE_HINTS = ("whisper", "transcribe", "diarize", "mai-transcribe")
_NON_TEXT_HINTS = (
    "embed", "embedding", "text-embedding", "rerank", "moderation",
    "dall-e", "dalle", "flux", "sora", "image-", "imagen", "sdxl",
    "tts", "speech", "whisper", "transcribe", "realtime", "audio",
)
_VISION_HINTS = (
    "claude", "gpt-4o", "gpt-4.1", "gpt-4.5", "gpt-5", "gpt-6",
    "o1", "o3", "o4", "gemini", "vl", "vision", "pixtral", "llama-3.2-11b",
    "llama-3.2-90b", "llama-4", "qwen2.5-vl", "qwen-vl",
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


def _canonical_endpoint(endpoint: str, custom_subdomain: str) -> str:
    trimmed = normalize_resource_base(endpoint)
    if custom_subdomain:
        if not trimmed or ".api.cognitive.microsoft.com" in trimmed.lower():
            return f"https://{custom_subdomain}.cognitiveservices.azure.com"
    return trimmed


def _custom_subdomain(endpoint: str, fallback: str = "") -> str:
    if fallback:
        return fallback
    host = (urllib.parse.urlparse(normalize_resource_base(endpoint)).hostname or "").lower()
    for suffix in (".cognitiveservices.azure.com", ".openai.azure.com", ".services.ai.azure.com"):
        if host.endswith(suffix):
            return host[: -len(suffix)]
    return ""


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
        props = item.get("properties") if isinstance(item.get("properties"), dict) else {}
        custom_sub = str(props.get("customSubDomainName") or "").strip()
        endpoint = _canonical_endpoint(str(props.get("endpoint") or ""), custom_sub)
        if not name:
            continue
        out.append({
            "id": arm_id,
            "name": name,
            "kind": kind,
            "location": location,
            "resourceGroup": _extract_resource_group(arm_id),
            "endpoint": endpoint,
            "customSubDomainName": custom_sub,
        })
    return out


def _parse_deployments(payload: bytes) -> list[dict[str, Any]]:
    data = json.loads(payload.decode("utf-8"))
    out: list[dict[str, Any]] = []
    for item in data.get("value") or []:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or "").strip()
        props = item.get("properties") if isinstance(item.get("properties"), dict) else {}
        state = str(props.get("provisioningState") or "").lower()
        if state and state not in ("succeeded", "accepted", "updating"):
            continue
        model = props.get("model") if isinstance(props.get("model"), dict) else {}
        caps = props.get("capabilities") if isinstance(props.get("capabilities"), dict) else {}
        if not name:
            continue
        out.append({
            "name": name,
            "modelName": str(model.get("name") or name),
            "modelFormat": str(model.get("format") or ""),
            "modelVersion": str(model.get("version") or ""),
            "capabilities": {str(k): str(v) for k, v in caps.items()},
        })
    return out


def _is_anthropic(name: str, fmt: str = "") -> bool:
    return "anthropic" in fmt.lower() or "claude" in name.lower()


def _is_vision_model(name: str, caps: dict[str, str] | None = None) -> bool:
    if caps:
        for key, val in caps.items():
            if "vision" in key.lower() and str(val).lower() == "true":
                return True
    low = name.lower()
    if any(bad in low for bad in _NON_TEXT_HINTS):
        return False
    if "deepseek" in low or "mistral" in low or "command-r" in low:
        return "vl" in low or "vision" in low or "pixtral" in low
    return any(hint in low for hint in _VISION_HINTS)


def _is_chat_text_model(name: str, caps: dict[str, str] | None = None) -> bool:
    low = name.lower()
    if any(bad in low for bad in _NON_TEXT_HINTS):
        return False
    if caps:
        if str(caps.get("embeddings", "")).lower() == "true":
            return False
        if str(caps.get("chatCompletion", "")).lower() == "true":
            return True
    return True


def _make_option(
    bucket: str,
    endpoint: str,
    model: str,
    wire_format: str,
    display_name: str,
    *,
    account_name: str = "",
    location: str = "",
    detail: str = "",
) -> dict[str, Any]:
    return {
        "id": f"{bucket}|{wire_format}|{endpoint}|{model}",
        "bucket": bucket,
        "endpoint": endpoint,
        "model": model,
        "wireFormat": wire_format,
        "displayName": display_name,
        "accountName": account_name,
        "location": location,
        "detail": detail,
    }


def classify_azure_resources(
    accounts: list[dict[str, Any]],
    deployments_by_account: dict[str, list[dict[str, Any]]],
) -> dict[str, Any]:
    """Classify ARM Cognitive Services accounts & deployments into the 4 capability buckets."""
    speech_streaming: list[dict[str, Any]] = []
    fast_transcription: list[dict[str, Any]] = []
    ai_text: list[dict[str, Any]] = []
    ai_vision: list[dict[str, Any]] = []
    total_deployments = 0

    for acc in accounts:
        kind_low = acc["kind"].lower()
        endpoint = acc["endpoint"]
        acc_name = acc["name"]
        loc = acc["location"]
        sub = _custom_subdomain(endpoint, acc.get("customSubDomainName", ""))

        # Speech-capable accounts directly offer Universal v2 streaming & Fast Transcription
        if kind_low in ("speechservices", "aiservices", "cognitiveservices") and endpoint:
            speech_streaming.append(_make_option(
                "speechStreaming",
                endpoint,
                "azure-speech-universal-v2",
                "speech_universal_v2",
                f"{acc_name} · Speech Universal v2 ({loc})",
                account_name=acc_name,
                location=loc,
                detail=f"{acc['kind']} · {loc}",
            ))
            fast_transcription.append(_make_option(
                "fastTranscription",
                endpoint,
                "MAI-Transcribe-2.5",
                "fast_transcription",
                f"{acc_name} · Fast Transcription ({loc})",
                account_name=acc_name,
                location=loc,
                detail=f"{acc['kind']} · {loc}",
            ))

        deps = deployments_by_account.get(acc["id"], [])
        total_deployments += len(deps)
        for dep in deps:
            dep_name = dep["name"]
            model_name = dep["modelName"]
            model_fmt = dep["modelFormat"]
            caps = dep.get("capabilities") or {}
            combined = f"{dep_name} {model_name}".lower()

            # 1. Streaming speech deployments
            if any(h in combined for h in _SPEECH_STREAMING_HINTS):
                if "mai" in combined:
                    rt_ep = f"https://{sub}.services.ai.azure.com" if sub else endpoint
                    speech_streaming.append(_make_option(
                        "speechStreaming",
                        rt_ep,
                        dep_name,
                        "mai_realtime",
                        f"{dep_name} · {acc_name} ({loc})",
                        account_name=acc_name,
                        location=loc,
                        detail="MAI Realtime (16 kHz)",
                    ))
                else:
                    rt_ep = f"https://{sub}.openai.azure.com" if sub else endpoint
                    speech_streaming.append(_make_option(
                        "speechStreaming",
                        rt_ep,
                        dep_name,
                        "openai_realtime",
                        f"{dep_name} · {acc_name} ({loc})",
                        account_name=acc_name,
                        location=loc,
                        detail="OpenAI Realtime (24 kHz)",
                    ))
                continue

            # 2. Batch audio transcription deployments
            if any(h in combined for h in _AUDIO_TRANSCRIBE_HINTS):
                wf = "fast_transcription" if "mai-transcribe" in combined else "openai_audio"
                fast_transcription.append(_make_option(
                    "fastTranscription",
                    endpoint,
                    dep_name,
                    wf,
                    f"{dep_name} · {acc_name} ({loc})",
                    account_name=acc_name,
                    location=loc,
                    detail="Fast Transcription" if wf == "fast_transcription" else "OpenAI Audio Transcriptions",
                ))
                continue

            # 3 & 4. Chat text & vision deployments
            if _is_chat_text_model(combined, caps):
                wf = "anthropic" if _is_anthropic(combined, model_fmt) else "openai"
                proto = "Anthropic /messages" if wf == "anthropic" else "OpenAI /chat/completions"
                ai_text.append(_make_option(
                    "aiText",
                    endpoint,
                    dep_name,
                    wf,
                    f"{dep_name} · {acc_name} ({loc})",
                    account_name=acc_name,
                    location=loc,
                    detail=proto,
                ))
                if _is_vision_model(combined, caps):
                    ai_vision.append(_make_option(
                        "aiVision",
                        endpoint,
                        dep_name,
                        wf,
                        f"{dep_name} · {acc_name} ({loc})",
                        account_name=acc_name,
                        location=loc,
                        detail=f"Vision · {proto}",
                    ))

    # Prefer MAI Realtime > OpenAI Realtime > Speech Universal v2 for streaming
    stream_rank = {"mai_realtime": 0, "openai_realtime": 1, "speech_universal_v2": 2}
    speech_streaming.sort(key=lambda o: (stream_rank.get(o["wireFormat"], 9), o["displayName"].lower()))
    fast_rank = {"fast_transcription": 0, "openai_audio": 1}
    fast_transcription.sort(key=lambda o: (fast_rank.get(o["wireFormat"], 9), o["displayName"].lower()))
    ai_text.sort(key=lambda o: (0 if o["wireFormat"] == "anthropic" else 1, o["displayName"].lower()))
    ai_vision.sort(key=lambda o: (0 if o["wireFormat"] == "anthropic" else 1, o["displayName"].lower()))

    return {
        "accountCount": len(accounts),
        "deploymentCount": total_deployments,
        "speechStreaming": speech_streaming,
        "fastTranscription": fast_transcription,
        "aiText": ai_text,
        "aiVision": ai_vision,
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
    if status != 200:
        raise RuntimeError(f"ARM accounts query failed (HTTP {status})")
    accounts = _parse_accounts(body)

    deployable = [
        acc for acc in accounts
        if acc["kind"].lower() in ("aiservices", "openai", "cognitiveservices")
        and acc["resourceGroup"]
    ]
    deployments_by_account: dict[str, list[dict[str, Any]]] = {}

    def _fetch_one(acc: dict[str, Any]) -> tuple[str, list[dict[str, Any]]]:
        rg = urllib.parse.quote(acc["resourceGroup"], safe="")
        name = urllib.parse.quote(acc["name"], safe="")
        url = (
            f"{ARM_BASE_URL}/subscriptions/{enc_sub}/resourceGroups/{rg}"
            f"/providers/Microsoft.CognitiveServices/accounts/{name}"
            f"/deployments?api-version={ARM_API_VERSION}"
        )
        code, dep_body = fetcher(url, headers, 20.0)
        if code != 200:
            return (acc["id"], [])
        try:
            return (acc["id"], _parse_deployments(dep_body))
        except (ValueError, UnicodeDecodeError):
            return (acc["id"], [])

    if deployable:
        with ThreadPoolExecutor(max_workers=min(8, len(deployable))) as pool:
            futures = [pool.submit(_fetch_one, acc) for acc in deployable]
            for fut in as_completed(futures):
                acc_id, deps = fut.result()
                deployments_by_account[acc_id] = deps

    return classify_azure_resources(accounts, deployments_by_account)


def classify_gateway_models(endpoint: str, model_ids: list[str]) -> dict[str, Any]:
    """Classify OpenAI-compatible gateway ``/v1/models`` IDs into the 4 capability buckets."""
    base = normalize_resource_base(endpoint)
    speech_streaming: list[dict[str, Any]] = []
    fast_transcription: list[dict[str, Any]] = []
    ai_text: list[dict[str, Any]] = []
    ai_vision: list[dict[str, Any]] = []

    seen: set[str] = set()
    for raw in model_ids:
        model = str(raw or "").strip()
        if not model or model in seen:
            continue
        seen.add(model)
        low = model.lower()

        if any(h in low for h in _SPEECH_STREAMING_HINTS):
            wf = "mai_realtime" if "mai" in low else "openai_realtime"
            speech_streaming.append(_make_option(
                "speechStreaming", base, model, wf, model,
                detail="MAI Streaming" if wf == "mai_realtime" else "OpenAI Realtime",
            ))
            continue

        if any(h in low for h in _AUDIO_TRANSCRIBE_HINTS):
            wf = "fast_transcription" if "mai-transcribe" in low else "openai_audio"
            fast_transcription.append(_make_option(
                "fastTranscription", base, model, wf, model,
                detail="Fast Transcription" if wf == "fast_transcription" else "Audio Transcriptions",
            ))
            continue

        if _is_chat_text_model(low):
            wf = "anthropic" if _is_anthropic(low) else "openai"
            proto = "Anthropic /v1/messages" if wf == "anthropic" else "OpenAI /v1/chat/completions"
            ai_text.append(_make_option("aiText", base, model, wf, model, detail=proto))
            if _is_vision_model(low):
                ai_vision.append(_make_option("aiVision", base, model, wf, model, detail=f"Vision · {proto}"))

    stream_rank = {"mai_realtime": 0, "openai_realtime": 1}
    speech_streaming.sort(key=lambda o: (stream_rank.get(o["wireFormat"], 9), o["model"].lower()))
    fast_rank = {"fast_transcription": 0, "openai_audio": 1}
    fast_transcription.sort(key=lambda o: (fast_rank.get(o["wireFormat"], 9), o["model"].lower()))
    ai_text.sort(key=lambda o: (0 if o["wireFormat"] == "anthropic" else 1, o["model"].lower()))
    ai_vision.sort(key=lambda o: (0 if o["wireFormat"] == "anthropic" else 1, o["model"].lower()))

    return {
        "accountCount": 1 if base else 0,
        "deploymentCount": len(seen),
        "speechStreaming": speech_streaming,
        "fastTranscription": fast_transcription,
        "aiText": ai_text,
        "aiVision": ai_vision,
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
        speech_ep = fast_ep if fast_wf == "fast_transcription" and fast_ep else stream_ep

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
            if fast_model and fast_model.lower() != "azure-speech-universal-v2":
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

        if fast_wf == "fast_transcription" and fast_model:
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

    if not patch:
        raise ValueError("At least one capability bucket must be selected")
    return patch
