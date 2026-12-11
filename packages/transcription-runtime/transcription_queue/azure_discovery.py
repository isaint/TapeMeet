"""Connection discovery shared with the macOS app (``RecorderCore/AzureResourceDiscovery.swift``).

4-layer discovery & filtering architecture (100% parity with macOS):
1. **Account Eligibility Gate**:
   - Requires ``customSubDomainName`` (or custom Azure host) for Entra ID tokens;
     accounts without one are recorded in ``skippedAccounts``.
   - Flags ``publicNetworkAccess == "Disabled"`` as ``privateOnly`` (deprioritized).
   - Inspects ``properties.endpoints`` keys to distinguish Speech Universal v2,
     Fast Transcription 2025-10-15 (enhanced) vs 2024-11-15 (standard), and
     Azure Translator (``TextTranslation``).
2. **4-Gate Deployment Filtering Pipeline**:
   - Gate 1: Lifecycle (``provisioningState``) + SKU (exclude ``*Batch*`` SKUs).
   - Gate 2: Hard task deny-list (embeddings, rerank, image-gen, video, OCR/doc,
     decision/moderation, TTS, legacy completions) evaluated BEFORE ARM
     ``capabilities`` so dirty ARM metadata cannot leak through.
   - Gate 3: Speech & Audio separation (pure streaming STT vs conversational
     realtime filtered out vs batch audio with explicit ``supportsDiarization``).
   - Gate 4: ARM ``capabilities`` gate (``chatCompletion == "false"`` rejected;
     ``chatCompletion == "true"`` admitted even for new Foundry vendors) +
     authoritative wire format (``anthropic`` vs ``openai``) + vision check.
3. **Speech Taxonomy & Implicit Translator**:
   - ``speechStreaming`` grouped into Deployed Streaming Models vs Azure Speech Native (Universal v2).
   - ``fastTranscription`` tiered into Enhanced 2025-10-15 vs Standard 2024-11-15 vs OpenAI Audio.
   - Auto-discovers ``translatorEndpoint`` when ``TextTranslation`` is present.
4. **Config Update Generation**:
   - :func:`selection_update` turns user picks into one whitelisted runtime config update.
   - Tokens and keys never leave the process: responses carry endpoints, names, and model ids only.
"""

from __future__ import annotations

import json
import re
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Callable, Mapping

from .core import AADTokenSource, PermanentError, RetryableError

ARM_BASE = "https://management.azure.com"
ARM_API_VERSION = "2024-10-01"
BUCKETS = ("speechStreaming", "fastTranscription", "aiText", "aiVision")

BUCKET_LABELS = {
    "speechStreaming": "Speech 实时流式",
    "fastTranscription": "快速转录 / 说话人分离",
    "aiText": "AI 文本与推理",
    "aiVision": "AI 视觉（看屏幕）",
}

FILTER_REASON_LABELS = {
    "notReady": ("Disabled / Not Ready", "Disabled"),
    "batchSku": ("Batch SKU (async only)", "Batch SKU"),
    "excludedTask": ("Non-interactive (image/embed/rerank/OCR/TTS)", "Non-interactive"),
    "nonChatCapability": ("Not Chat Completions (Codex / Responses only)", "Non-Chat"),
    "conversationalRealtime": ("Conversational Realtime (not pure STT)", "Conv Realtime"),
    "unsupportedModel": ("Unrecognized interactive model", "Unsupported"),
}

#: (argv, timeout) -> (exit code, stdout, stderr)
Runner = Callable[[list[str], float], tuple[int, str, str]]
#: (url, bearer token) -> (HTTP status, parsed JSON or None)
Fetcher = Callable[[str, str], tuple[int, Any]]

_SUBSCRIPTION_ID = re.compile(r"^[0-9a-fA-F-]{8,64}$")
_REGION = re.compile(r"^[a-z0-9]{2,40}$")


# --------------------------------------------------------------------------- CLI


def default_runner(args: list[str], timeout: float) -> tuple[int, str, str]:
    az = AADTokenSource.resolve_executable("az")
    if not az:
        return 127, "", "Azure CLI not found"
    kwargs: dict[str, Any] = {"capture_output": True, "text": True, "encoding": "utf-8",
                              "errors": "replace", "check": False, "timeout": timeout}
    if sys.platform == "win32":
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        result = subprocess.run([az, *args], **kwargs)
    except FileNotFoundError:
        return 127, "", "Azure CLI not found"
    except subprocess.TimeoutExpired:
        return -2, "", "timed out"
    except OSError as exc:
        return 127, "", str(exc)
    return result.returncode, result.stdout or "", result.stderr or ""


def _last_line(text: str, fallback: str) -> str:
    lines = [line.strip() for line in (text or "").splitlines() if line.strip()]
    return lines[-1][:200] if lines else fallback


def _subscription(obj: Mapping[str, Any]) -> dict[str, Any] | None:
    sub_id = str(obj.get("id") or "").strip()
    if not sub_id:
        return None
    user = obj.get("user") if isinstance(obj.get("user"), Mapping) else {}
    return {
        "id": sub_id,
        "name": str(obj.get("name") or ""),
        "tenantId": str(obj.get("tenantId") or ""),
        "user": str(user.get("name") or ""),
        "isDefault": bool(obj.get("isDefault", False)),
        "state": str(obj.get("state") or "Enabled"),
    }


def cli_subscriptions(runner: Runner | None = None) -> dict[str, Any]:
    """``az account show`` + ``az account list``: login state and enabled subscriptions."""
    runner = runner or default_runner
    code, out, err = runner(["account", "show", "-o", "json"], 15)
    if code in (127, -1):
        return {"installed": False, "loggedIn": False, "current": None, "subscriptions": [],
                "detail": "未检测到 Azure CLI（winget install Microsoft.AzureCLI）"}
    current = None
    if code == 0:
        try:
            current = _subscription(json.loads(out or "{}"))
        except ValueError:
            current = None
    if current is None:
        detail = "检查登录状态超时" if code == -2 else "已安装 Azure CLI，但尚未登录（点「一键登录」）"
        return {"installed": True, "loggedIn": False, "current": None, "subscriptions": [],
                "detail": detail}
    subs: list[dict[str, Any]] = []
    code, out, _ = runner(["account", "list", "-o", "json"], 20)
    if code == 0:
        try:
            items = json.loads(out or "[]")
        except ValueError:
            items = []
        for item in items if isinstance(items, list) else []:
            sub = _subscription(item) if isinstance(item, Mapping) else None
            if sub and sub["state"].lower() in ("enabled", ""):
                subs.append(sub)
    if not any(s["id"] == current["id"] for s in subs):
        subs.insert(0, current)
    subs.sort(key=lambda s: (not s["isDefault"], s["name"].lower()))
    return {"installed": True, "loggedIn": True, "current": current, "subscriptions": subs,
            "detail": f"已登录 {current['user'] or 'Azure CLI'}"}


def set_subscription(subscription_id: str, runner: Runner | None = None) -> dict[str, Any]:
    """``az account set`` so ``az account get-access-token`` (and every AAD call) uses it."""
    runner = runner or default_runner
    if not _SUBSCRIPTION_ID.fullmatch(subscription_id or ""):
        raise PermanentError("订阅 ID 无效")
    code, _, err = runner(["account", "set", "--subscription", subscription_id], 20)
    if code != 0:
        raise RetryableError(f"切换订阅失败：{_last_line(err, '未知错误')}")
    AADTokenSource.reset_cache()
    return cli_subscriptions(runner)


def arm_token(subscription_id: str | None, runner: Runner | None = None) -> str:
    runner = runner or default_runner
    args = ["account", "get-access-token", "--resource", "https://management.azure.com/", "-o", "json"]
    if subscription_id:
        args += ["--subscription", subscription_id]
    code, out, err = runner(args, 25)
    if code == 0:
        try:
            token = str(json.loads(out or "{}").get("accessToken") or "")
        except ValueError:
            token = ""
        if token:
            return token
    raise RetryableError(f"获取 ARM 令牌失败：{_last_line(err, '请先 az login')}")


# --------------------------------------------------------------------------- ARM


def default_fetcher(url: str, token: str) -> tuple[int, Any]:
    request = urllib.request.Request(url, headers={"Authorization": f"Bearer {token}"}, method="GET")
    try:
        with urllib.request.urlopen(request, timeout=20) as response:
            return response.status, json.loads(response.read().decode("utf-8") or "null")
    except urllib.error.HTTPError as exc:
        return exc.code, None
    except (urllib.error.URLError, TimeoutError, OSError, ValueError):
        return 0, None


def resource_group(resource_id: str) -> str:
    parts = resource_id.split("/")
    for i, part in enumerate(parts[:-1]):
        if part.lower() == "resourcegroups":
            return parts[i + 1]
    return ""


def _custom_subdomain(endpoint: str, fallback: str = "") -> str:
    if (fallback or "").strip():
        return fallback.strip()
    host = (urllib.parse.urlparse((endpoint or "").strip()).hostname or "").lower()
    for suffix in (".cognitiveservices.azure.com", ".openai.azure.com", ".services.ai.azure.com"):
        if host.endswith(suffix):
            sub = host[: -len(suffix)]
            if sub:
                return sub
    return ""


def canonical_endpoint(account: Mapping[str, Any]) -> str:
    """Resource base URL; AAD requires a custom sub-domain, never a regional host."""
    endpoint = str(account.get("endpoint") or "").strip().rstrip("/")
    custom = str(account.get("customSubDomainName") or "").strip()
    if not _custom_subdomain(endpoint, custom):
        return ""
    if custom and (not endpoint or ".api.cognitive.microsoft.com" in endpoint.lower()):
        return f"https://{custom}.cognitiveservices.azure.com"
    return endpoint


def _ai_foundry_endpoint(account: Mapping[str, Any]) -> str:
    base = canonical_endpoint(account)
    custom = _custom_subdomain(base, str(account.get("customSubDomainName") or ""))
    if account.get("kind", "").lower() == "aiservices" and custom:
        return f"https://{custom}.services.ai.azure.com"
    return base


def _is_relevant_kind(kind: str) -> bool:
    return kind.lower() in ("aiservices", "openai", "cognitiveservices", "speechservices", "texttranslation")


def parse_accounts(payload: Any) -> list[dict[str, Any]]:
    values = payload.get("value") if isinstance(payload, Mapping) else None
    accounts = []
    for item in values if isinstance(values, list) else []:
        if not isinstance(item, Mapping) or not item.get("id") or not item.get("name"):
            continue
        props = item.get("properties") if isinstance(item.get("properties"), Mapping) else {}
        sku_obj = item.get("sku") if isinstance(item.get("sku"), Mapping) else {}
        raw_ep = str(props.get("endpoint") or "")
        custom = str(props.get("customSubDomainName") or "").strip()
        raw_eps = props.get("endpoints") if isinstance(props.get("endpoints"), Mapping) else {}
        endpoints = {str(k): str(v) for k, v in raw_eps.items() if isinstance(k, str)}
        pub_net = str(props.get("publicNetworkAccess") or "Enabled")
        has_sub = bool(_custom_subdomain(raw_ep, custom))
        accounts.append({
            "id": str(item["id"]),
            "name": str(item["name"]),
            "kind": str(item.get("kind") or ""),
            "location": str(item.get("location") or ""),
            "skuName": str(sku_obj.get("name") or ""),
            "endpoint": raw_ep,
            "customSubDomainName": custom,
            "hasCustomSubdomain": has_sub,
            "endpoints": endpoints,
            "publicNetworkAccess": pub_net,
            "privateOnly": pub_net.strip().lower() == "disabled",
        })
    return accounts


def _parse_deployments_raw(payload: Any) -> list[dict[str, Any]]:
    values = payload.get("value") if isinstance(payload, Mapping) else None
    deployments = []
    for item in values if isinstance(values, list) else []:
        if not isinstance(item, Mapping) or not item.get("name"):
            continue
        props = item.get("properties") if isinstance(item.get("properties"), Mapping) else {}
        model = props.get("model") if isinstance(props.get("model"), Mapping) else {}
        caps = props.get("capabilities") if isinstance(props.get("capabilities"), Mapping) else {}
        sku = item.get("sku") if isinstance(item.get("sku"), Mapping) else {}
        deployments.append({
            "name": str(item["name"]),
            "modelName": str(model.get("name") or item["name"]),
            "modelFormat": str(model.get("format") or ""),
            "modelVersion": str(model.get("version") or ""),
            "provisioningState": str(props.get("provisioningState") or "Succeeded"),
            "skuName": str(sku.get("name") or ""),
            "skuCapacity": int(sku.get("capacity") or 0),
            "capabilities": {str(k): str(v) for k, v in caps.items()},
        })
    return deployments


def parse_deployments(payload: Any) -> list[dict[str, Any]]:
    """Parse ready, non-batch ARM deployments (kept for callers expecting pre-filtered list)."""
    out = []
    for dep in _parse_deployments_raw(payload):
        state = dep["provisioningState"].lower()
        if state not in ("", "succeeded", "accepted", "updating"):
            continue
        if "batch" in dep["skuName"].lower():
            continue
        out.append(dep)
    return out


def _supports_deployments(account: Mapping[str, Any]) -> bool:
    return (account["kind"].lower() in ("aiservices", "openai", "cognitiveservices")
            and bool(canonical_endpoint(account)))


def _lower_endpoint_keys(account: Mapping[str, Any]) -> list[str]:
    eps = account.get("endpoints")
    if not isinstance(eps, Mapping):
        return []
    return [str(k).lower() for k in eps.keys()]


def _supports_speech(account: Mapping[str, Any]) -> bool:
    if not canonical_endpoint(account):
        return False
    kind = account["kind"].lower()
    keys = _lower_endpoint_keys(account)
    if keys:
        has_stt = any("speech to text" in k or "speech services" in k for k in keys)
        has_token = any(k == "token" or "sts" in k for k in keys)
        return has_stt and (has_token or kind == "speechservices")
    return kind in ("speechservices", "aiservices", "cognitiveservices")


def _fast_transcription_tier(account: Mapping[str, Any]) -> str | None:
    """Return ``'enhanced'`` (2025-10-15), ``'standard'`` (2024-11-15), or ``None``."""
    if not canonical_endpoint(account):
        return None
    kind = account["kind"].lower()
    keys = _lower_endpoint_keys(account)
    if keys:
        if any("speech to text 2025-10-15" in k for k in keys):
            return "enhanced"
        if any("speech to text 2024-11-15" in k or "speech to text" in k for k in keys):
            return "standard"
        return None
    if kind in ("speechservices", "aiservices", "cognitiveservices"):
        return "enhanced"
    return None


def _supports_mai_realtime(account: Mapping[str, Any]) -> bool:
    """True when an AIServices account exposes resource-native MAI Realtime + Speech STT."""
    if not canonical_endpoint(account):
        return False
    if account["kind"].lower() != "aiservices":
        return False
    keys = _lower_endpoint_keys(account)
    if not keys:
        return False
    return _supports_speech(account) and any("mai realtime" in k for k in keys)


def _supports_translator(account: Mapping[str, Any]) -> bool:
    if not canonical_endpoint(account):
        return False
    kind = account["kind"].lower()
    if kind == "texttranslation":
        return True
    return any("texttranslation" in k or "translator" in k for k in _lower_endpoint_keys(account))


def _next_arm_link(payload: Any) -> str | None:
    if not isinstance(payload, Mapping):
        return None
    raw = payload.get("nextLink")
    if isinstance(raw, str) and raw.startswith(ARM_BASE + "/"):
        return raw
    return None


def _fetch_arm_pages(initial_url: str, token: str, fetcher: Fetcher, max_pages: int = 50) -> tuple[int, list[dict[str, Any]]]:
    """Follow ARM ``nextLink`` pagination and return ``(first_non200_or_200, merged_values)``."""
    merged: list[dict[str, Any]] = []
    seen: set[str] = set()
    url: str | None = initial_url
    for _ in range(max_pages):
        if not url or url in seen:
            break
        seen.add(url)
        code, payload = fetcher(url, token)
        if code != 200:
            return code, merged
        if isinstance(payload, Mapping):
            vals = payload.get("value")
            if isinstance(vals, list):
                merged.extend(v for v in vals if isinstance(v, dict))
        url = _next_arm_link(payload)
    return 200, merged


def discover_azure(subscription_id: str | None = None, runner: Runner | None = None,
                   fetcher: Fetcher | None = None) -> dict[str, Any]:
    """List Cognitive Services accounts (+ deployments, in parallel) and classify them."""
    runner = runner or default_runner
    fetcher = fetcher or default_fetcher
    if not subscription_id:
        status = cli_subscriptions(runner)
        if not status["loggedIn"]:
            raise PermanentError(status["detail"])
        subscription_id = status["current"]["id"]
    if not _SUBSCRIPTION_ID.fullmatch(subscription_id):
        raise PermanentError("订阅 ID 无效")
    token = arm_token(subscription_id, runner)
    sub = urllib.parse.quote(subscription_id, safe="")
    code, raw_accounts = _fetch_arm_pages(
        f"{ARM_BASE}/subscriptions/{sub}/providers/Microsoft.CognitiveServices/accounts"
        f"?api-version={ARM_API_VERSION}", token, fetcher)
    if code in (401, 403):
        raise PermanentError(f"没有权限列出资源（HTTP {code}）：需要订阅或资源组的 Reader 角色")
    if code != 200:
        raise RetryableError(f"查询 Cognitive Services 资源失败（HTTP {code or '网络错误'}）")
    accounts = parse_accounts({"value": raw_accounts})

    def deployments_of(account: Mapping[str, Any]) -> tuple[str, list[dict[str, Any]], str | None]:
        rg = resource_group(account["id"])
        if not rg or not _supports_deployments(account):
            return account["id"], [], None
        url = (f"{ARM_BASE}/subscriptions/{sub}/resourceGroups/{urllib.parse.quote(rg, safe='')}"
               f"/providers/Microsoft.CognitiveServices/accounts/"
               f"{urllib.parse.quote(account['name'], safe='')}/deployments?api-version={ARM_API_VERSION}")
        status, raw_deps = _fetch_arm_pages(url, token, fetcher)
        if status == 200:
            return account["id"], _parse_deployments_raw({"value": raw_deps}), None
        if status in (401, 403):
            return account["id"], [], f"{account['name']}：无权读取部署列表（HTTP {status}，需 Reader 角色）"
        return account["id"], [], None

    by_account: dict[str, list[dict[str, Any]]] = {}
    rbac_warnings: list[str] = []
    if accounts:
        with ThreadPoolExecutor(max_workers=min(8, len(accounts))) as pool:
            for account_id, deps, warn in pool.map(deployments_of, accounts):
                by_account[account_id] = deps
                if warn:
                    rbac_warnings.append(warn)
    catalog = classify_azure(accounts, by_account, rbac_warnings=rbac_warnings)
    catalog["subscriptionId"] = subscription_id
    return catalog


# ------------------------------------------------------------------- classification

_EXCLUDED_CATEGORIES: tuple[tuple[tuple[str, ...], str], ...] = (
    (("embedding", "embed-", "text-embedding", "ada-002", "bge-"), "Embedding model"),
    (("rerank",), "Rerank model"),
    (("dall-e", "dalle", "gpt-image", "mai-image", "flux", "stable-diffusion", "sdxl", "imagen"), "Image generation / editing model"),
    (("sora", "veo"), "Video generation model"),
    (("-ocr", "ocr-", "document-ai", "document-intelligence", "-parse-", "computer-vision"), "OCR / document parsing model"),
    (("decision", "moderation", "content-safety"), "Decision / content-safety model"),
    (("tts", "text-to-speech", "audio-preview", "gpt-4o-audio"), "TTS / audio-output model"),
    (("text-davinci", "davinci", "curie", "babbage"), "Legacy completion model"),
)

_CHAT_HINTS = (
    "claude", "gpt-4", "gpt-5", "gpt-6", "gpt-3.5", "gpt-35", "gpt-oss",
    "o1", "o3", "o4",
    "deepseek", "kimi", "mistral", "ministral", "codestral", "pixtral",
    "phi-", "phi3", "phi4", "llama", "grok", "mai-thinking", "mai-ds", "mai-1", "mai-2",
    "gemini", "gemma", "qwen", "glm-", "command-", "jamba", "cohere", "moonshot",
    "yi-", "internlm", "minicpm", "smollm",
)

_LOCAL_ASR_HINTS = (
    "whisper", "sensevoice", "paraformer", "funasr",
    "voxtral", "parakeet", "moonshine",
)

_CHAT_FORMATS = (
    "anthropic", "openai", "deepseek", "mistral", "meta", "xai",
    "moonshot", "cohere", "google", "fireworks",
)


def _cap_flag(caps: Mapping[str, Any] | None, key: str) -> bool | None:
    if not caps:
        return None
    target = key.lower()
    for k, v in caps.items():
        if str(k).lower() == target:
            low = str(v).strip().lower()
            if low == "true":
                return True
            if low == "false":
                return False
    return None


def _excluded_reason(combined_lower: str) -> str | None:
    for needles, detail in _EXCLUDED_CATEGORIES:
        if any(k in combined_lower for k in needles):
            return detail
    return None


def _is_vision(n: str, fmt: str, caps: Mapping[str, Any] | None = None) -> bool:
    if _cap_flag(caps, "vision") is True:
        return True
    if "claude" in n or "anthropic" in fmt:
        return True
    if any(k in n for k in ("gpt-4o", "gpt-4.1", "gpt-4-1", "gpt-4-turbo", "gpt-4-vision", "gpt-5", "gpt-6")) \
            and "codex" not in n:
        return True
    if ("o3" in n and "o3-mini" not in n) or "o4-mini" in n:
        return True
    if "gemini" in n:
        return True
    if "llama-4-maverick" in n or "llama-4-scout" in n or ("llama" in n and "vision" in n):
        return True
    if "phi" in n and ("vision" in n or "multimodal" in n):
        return True
    if "qwen" in n and "vl" in n:
        return True
    return any(k in n for k in (
        "pixtral", "-vl", "grok-2-vision", "grok-4",
        "llava", "minicpm-v", "internvl", "gemma3", "gemma-3", "moondream",
    ))


def _text_priority(n: str, anthropic: bool) -> int:
    if "claude-sonnet" in n:
        return 10
    if "claude-opus" in n:
        return 12
    if any(k in n for k in ("gpt-5.4", "gpt-5-4", "gpt-5.5", "gpt-5-5", "gpt-6")):
        return 15
    if "gpt-5" in n:
        return 18
    if any(k in n for k in ("gpt-4.1", "gpt-4-1", "gpt-4o")):
        return 20
    if "claude-haiku" in n:
        return 22
    if "mai-thinking" in n or "mai-ds" in n:
        return 23
    if anthropic:
        return 24
    if any(k in n for k in ("deepseek", "kimi", "gemini", "grok")):
        return 28
    return 35


def _vision_priority(n: str) -> int:
    if "claude-sonnet" in n:
        return 10
    if any(k in n for k in ("gpt-5.4", "gpt-5-4", "gpt-5.5", "gpt-5-5", "gpt-6")):
        return 14
    if any(k in n for k in ("gpt-4.1", "gpt-4-1", "gpt-4o")):
        return 18
    if "claude-opus" in n:
        return 20
    if "gpt-5" in n:
        return 22
    if "claude-haiku" in n:
        return 24
    if "gemini" in n:
        return 26
    return 32


def _evaluate_model(
    model_id: str,
    model_name: str = "",
    fmt: str = "",
    capabilities: Mapping[str, Any] | None = None,
    provisioning_state: str = "Succeeded",
    sku_name: str = "",
) -> tuple[list[tuple[str, str, int, bool | None]], tuple[str, str] | None]:
    """4-gate classifier returning ``(matches, filtered_tuple_or_None)``.

    Each match is ``(bucket, wireFormat, priority, supportsDiarization)``.
    """
    state = (provisioning_state or "Succeeded").strip().lower()
    if state not in ("", "succeeded", "accepted", "updating"):
        return [], ("notReady", f"provisioningState={provisioning_state}")

    if "batch" in (sku_name or "").lower():
        return [], ("batchSku", f"SKU={sku_name}")

    base_name = model_name or model_id
    n = f"{model_id} {base_name}".lower()
    fmt_l = (fmt or "").lower()

    if re.search(r"(^|[-_ ])batch($|[-_ ])", n):
        return [], ("batchSku", "Batch deployment name")

    # Gate 2: hard task deny-list BEFORE capabilities (catches dirty ARM metadata like Cohere-rerank)
    excl = _excluded_reason(n)
    if excl:
        return [], ("excludedTask", excl)

    # Gate 3: Speech & Audio separation
    mai = "mai-transcribe" in n or "mai_transcribe" in n
    rt_stt_cap = _cap_flag(capabilities, "realtimeTranscription") is True
    if (mai and "stream" in n) or (rt_stt_cap and "mai" in n):
        return [("speechStreaming", "maiRealtime", 5 if ("2.5" in n or "2-5" in n) else 8, None)], None

    if rt_stt_cap or "gpt-live-transcribe" in n or ("realtime" in n and any(k in n for k in ("whisper", "transcribe"))):
        prio = 18 if "whisper" in n else 22 if "live-transcribe" in n else 25
        return [("speechStreaming", "openaiRealtime", prio, None)], None

    is_qwen_asr = "qwen" in n and ("asr" in n or "audio" in n)
    is_batch_audio = (
        not any(k in n for k in ("stream", "realtime", "live-transcribe"))
        and (
            mai
            or "transcribe" in n
            or is_qwen_asr
            or any(k in n for k in _LOCAL_ASR_HINTS)
            or _cap_flag(capabilities, "audioTranscriptions") is True
        )
    )
    if is_batch_audio:
        diarize = mai or ("diarize" in n)
        if "mai-transcribe-2.5" in n or "mai-transcribe-2-5" in n:
            prio = 8
        elif mai:
            prio = 14
        elif diarize:
            prio = 18
        elif "transcribe" in n:
            prio = 22
        else:
            prio = 28
        return [("fastTranscription", "fastTranscription" if mai else "openaiAudio", prio, diarize)], None

    if (
        "realtime" in n
        or _cap_flag(capabilities, "realtime") is True
        or _cap_flag(capabilities, "realtimeLive") is True
        or _cap_flag(capabilities, "realtimeTranslation") is True
    ):
        return [], ("conversationalRealtime", "Conversational realtime model (not pure STT)")

    # Gate 4: ARM capabilities gate + chat model admission
    chat_cap = _cap_flag(capabilities, "chatCompletion")
    if chat_cap is False:
        return [], ("nonChatCapability", "ARM capabilities.chatCompletion=false")

    if "codex" in n and chat_cap is not True:
        return [], ("nonChatCapability", "Codex / non-chat model")

    chat_admitted = (
        chat_cap is True
        or any(k in n for k in _CHAT_HINTS)
        or any(k in fmt_l for k in _CHAT_FORMATS)
    )
    if not chat_admitted:
        return [], ("unsupportedModel", f"format={fmt or 'unknown'}")

    anthropic = "claude" in n or "anthropic" in fmt_l
    wire = "anthropic" if anthropic else "openai"
    tier = 3 if re.search(r"[-_](mini|nano)(?![a-z0-9])", n) else 0
    matches: list[tuple[str, str, int, bool | None]] = [
        ("aiText", wire, _text_priority(n, anthropic) + tier, None),
    ]
    if _is_vision(base_name.lower(), fmt_l, capabilities):
        matches.append(("aiVision", wire, _vision_priority(base_name.lower()) + tier, None))
    return matches, None


def classify_model(model_id: str, model_name: str = "", fmt: str = "") -> list[tuple[str, str, int]]:
    """``[(bucket, wireFormat, priority)]`` for one deployment / gateway model id."""
    matches, _ = _evaluate_model(model_id, model_name, fmt)
    return [(b, w, p) for b, w, p, _ in matches]


def _normalize_local_endpoint(endpoint: str) -> str:
    t = (endpoint or "").strip()
    if not t:
        return ""
    if "://" not in t:
        t = "http://" + t
    t = t.rstrip("/")
    for suffix in ("/api/tags", "/openai/v1", "/v1"):
        if t.endswith(suffix):
            t = t[: -len(suffix)].rstrip("/")
            break
    return t


def classify_local(
    asr_endpoint: str,
    asr_models: list[str] | tuple[str, ...],
    llm_endpoint: str,
    llm_models: list[str] | tuple[str, ...],
    custom_asr_model: str = "",
) -> dict[str, Any]:
    """Classify local offline ASR (Whisper/Qwen-ASR/SenseVoice) and LLM/VLM (Ollama/LM Studio/mlx-lm)
    endpoints into the canonical 4 capability buckets (zero API key, $0 cost)."""
    asr_base = _normalize_local_endpoint(asr_endpoint)
    llm_base = _normalize_local_endpoint(llm_endpoint)

    fast: list[dict[str, Any]] = []
    ai_text: list[dict[str, Any]] = []
    ai_vision: list[dict[str, Any]] = []
    filtered: list[dict[str, Any]] = []

    asr_list = [m.strip() for m in asr_models if isinstance(m, str) and m.strip()]
    custom_trim = (custom_asr_model or "").strip()
    if custom_trim and all(m.lower() != custom_trim.lower() for m in asr_list):
        asr_list.insert(0, custom_trim)

    if asr_base:
        for mid in asr_list:
            low = mid.lower()
            is_known = (
                mid == custom_trim
                or low == "whisper-1"
                or ("qwen" in low and ("asr" in low or "audio" in low))
                or any(k in low for k in _LOCAL_ASR_HINTS)
                or "transcribe" in low
            )
            if not is_known:
                continue
            if "qwen" in low and ("asr" in low or "audio" in low):
                prio = 10
            elif any(k in low for k in ("sensevoice", "paraformer", "funasr")):
                prio = 12
            elif "large-v3-turbo" in low or "turbo" in low:
                prio = 14
            elif "large-v3" in low or "whisper" in low:
                prio = 16
            else:
                prio = 22
            fast.append({
                "bucket": "fastTranscription",
                "displayName": f"{mid}（本机离线）",
                "detail": "本机语音转写 · /v1/audio/transcriptions · 双轨自动标「我」 · 成本 $0",
                "endpoint": asr_base,
                "model": mid,
                "modelName": mid,
                "wireFormat": "openaiAudio",
                "accountName": urllib.parse.urlparse(asr_base).hostname or "localhost",
                "accountKind": "LocalASR",
                "location": "local",
                "priority": prio,
                "supportsDiarization": False,
            })

    if llm_base:
        for raw_id in llm_models:
            if not isinstance(raw_id, str) or not raw_id.strip():
                continue
            mid = raw_id.strip()
            low = mid.lower()
            if ("qwen" in low and ("asr" in low or "audio" in low)) or any(k in low for k in _LOCAL_ASR_HINTS):
                fast.append({
                    "bucket": "fastTranscription",
                    "displayName": f"{mid}（本机离线）",
                    "detail": "本机语音转写 · /v1/audio/transcriptions · 成本 $0",
                    "endpoint": llm_base,
                    "model": mid,
                    "modelName": mid,
                    "wireFormat": "openaiAudio",
                    "accountName": urllib.parse.urlparse(llm_base).hostname or "localhost",
                    "accountKind": "LocalASR",
                    "location": "local",
                    "priority": 15,
                    "supportsDiarization": False,
                })
                continue
            excl = _excluded_reason(low)
            if excl:
                filtered.append({"deploymentName": mid, "modelName": mid, "reason": "excludedTask", "reasonDetail": excl})
                continue
            text_prio = 10 if "qwen3" in low else 12 if "qwen" in low else 15 if "deepseek" in low else 18 if any(k in low for k in ("llama", "gemma", "mistral")) else 25
            ai_text.append({
                "bucket": "aiText",
                "displayName": f"{mid}（本机）",
                "detail": "本机大模型 · /v1/chat/completions · 完全离线 · 成本 $0",
                "endpoint": llm_base,
                "model": mid,
                "modelName": mid,
                "wireFormat": "openai",
                "accountName": urllib.parse.urlparse(llm_base).hostname or "localhost",
                "accountKind": "LocalLLM",
                "location": "local",
                "priority": text_prio,
            })
            if _is_vision(low, ""):
                ai_vision.append({
                    "bucket": "aiVision",
                    "displayName": f"{mid}（本机视觉）",
                    "detail": "本机多模态视觉 · /v1/chat/completions · 成本 $0",
                    "endpoint": llm_base,
                    "model": mid,
                    "modelName": mid,
                    "wireFormat": "openai",
                    "accountName": urllib.parse.urlparse(llm_base).hostname or "localhost",
                    "accountKind": "LocalVision",
                    "location": "local",
                    "priority": 10 if "qwen" in low else 18,
                })

    def _sort(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
        seen: set[tuple[str, str, str]] = set()
        out: list[dict[str, Any]] = []
        for item in sorted(items, key=lambda x: (x["priority"], x["displayName"].lower())):
            k = (item["endpoint"], item["model"], item["wireFormat"])
            if k in seen:
                continue
            seen.add(k)
            out.append(item)
        return out

    return {
        "speechStreaming": [],
        "fastTranscription": _sort(fast),
        "aiText": _sort(ai_text),
        "aiVision": _sort(ai_vision),
        "accountCount": (1 if asr_base else 0) + (1 if llm_base and llm_base != asr_base else 0),
        "deploymentCount": len(asr_list) + len(llm_models),
        "filteredDeployments": filtered,
    }


_WIRE_NOTES = {
    "anthropic": "Anthropic Messages",
    "openai": "OpenAI Chat",
    "speechUniversalV2": "Speech Universal v2",
    "maiRealtime": "MAI Realtime WebSocket",
    "openaiRealtime": "OpenAI Realtime WebSocket",
    "fastTranscription": "Fast Transcription 2025-10-15 + 说话人分离",
    "fastTranscriptionStandard": "Fast Transcription 2024-11-15（标准）+ 说话人分离",
    "openaiAudio": "Audio Transcriptions",
}

#: Wire formats this Windows build can drive per bucket. Windows live captions
#: speak the Azure Speech WebSocket only; the rest are listed but flagged.
_WINDOWS_WIRES = {
    "speechStreaming": {"speechUniversalV2"},
    "fastTranscription": {"fastTranscription", "fastTranscriptionStandard", "openaiAudio"},
    "aiText": {"openai", "anthropic"},
    "aiVision": {"openai", "anthropic"},
}


def _option(
    bucket: str,
    wire: str,
    priority: int,
    *,
    display: str,
    detail: str,
    endpoint: str,
    model: str,
    model_name: str,
    account: Mapping[str, Any] | None = None,
    vision: bool = False,
    group: str = "",
    sku_name: str = "",
    supports_diarization: bool | None = None,
    private_only: bool = False,
    tags: list[str] | None = None,
) -> dict[str, Any]:
    return {
        "id": f"{bucket}|{endpoint}|{model}|{wire}",
        "bucket": bucket,
        "displayName": display,
        "detail": detail,
        "endpoint": endpoint,
        "model": model,
        "modelName": model_name,
        "wireFormat": wire,
        "accountName": (account or {}).get("name", ""),
        "accountKind": (account or {}).get("kind", ""),
        "location": (account or {}).get("location", ""),
        "priority": priority,
        "visionCapable": vision,
        "supportedOnWindows": wire in _WINDOWS_WIRES[bucket],
        "group": group,
        "skuName": sku_name,
        "supportsDiarization": supports_diarization,
        "privateOnly": private_only,
        "tags": list(tags or []),
    }


def _finish(
    buckets: dict[str, list[dict[str, Any]]],
    accounts: int,
    deployments: int,
    *,
    translator_endpoint: str | None = None,
    filtered_deployments: list[dict[str, Any]] | None = None,
    skipped_accounts: list[dict[str, Any]] | None = None,
    rbac_warnings: list[str] | None = None,
) -> dict[str, Any]:
    out: dict[str, Any] = {
        "accountCount": accounts,
        "deploymentCount": deployments,
        "translatorEndpoint": translator_endpoint,
        "filteredDeployments": list(filtered_deployments or []),
        "skippedAccounts": list(skipped_accounts or []),
        "rbacWarnings": list(rbac_warnings or []),
    }
    for bucket in BUCKETS:
        seen: set[str] = set()
        unique = [o for o in buckets[bucket] if not (o["id"] in seen or seen.add(o["id"]))]
        unique.sort(key=lambda o: (not o["supportedOnWindows"], bool(o.get("privateOnly")), o["priority"], o["displayName"].lower()))
        out[bucket] = unique
    out["recommended"] = {
        bucket: next((o["id"] for o in out[bucket] if o["supportedOnWindows"]), None) for bucket in BUCKETS
    }
    return out


def classify_azure(
    accounts: list[dict[str, Any]],
    deployments_by_account: Mapping[str, list[dict[str, Any]]],
    *,
    rbac_warnings: list[str] | None = None,
) -> dict[str, Any]:
    buckets: dict[str, list[dict[str, Any]]] = {b: [] for b in BUCKETS}
    filtered_deployments: list[dict[str, Any]] = []
    skipped_accounts: list[dict[str, Any]] = []
    translator_candidates: list[tuple[int, str]] = []
    total_ready_deployments = 0

    for account in accounts:
        endpoint = canonical_endpoint(account)
        if not endpoint:
            if _is_relevant_kind(account.get("kind", "")):
                skipped_accounts.append({
                    "name": account["name"],
                    "kind": account.get("kind", ""),
                    "location": account.get("location", ""),
                    "reason": "未开启自定义域名（Entra ID / AAD 鉴权需要自定义域名）",
                })
            continue
        private_only = bool(account.get("privateOnly"))
        priv_penalty = 100 if private_only else 0
        loc = account.get("location") or ""
        tag = account["name"] if (not loc or loc.lower() in account["name"].lower()) else f"{account['name']} · {loc}"
        if private_only:
            tag += " · 仅内网"

        if _supports_translator(account):
            t_prio = (0 if account["kind"].lower() == "texttranslation" else 10) + priv_penalty
            translator_candidates.append((t_prio, endpoint))
        deps = deployments_by_account.get(account["id"], [])
        has_deployed_mai_streaming = any(
            str(d.get("provisioningState") or "Succeeded").lower() in ("", "succeeded", "accepted", "updating")
            and "batch" not in str(d.get("skuName") or "").lower()
            and (
                (
                    ("mai-transcribe" in f"{d.get('name', '')} {d.get('modelName', '')}".lower()
                     or "mai_transcribe" in f"{d.get('name', '')} {d.get('modelName', '')}".lower())
                    and "stream" in f"{d.get('name', '')} {d.get('modelName', '')}".lower()
                )
                or (
                    _cap_flag(d.get("capabilities"), "realtimeTranscription") is True
                    and "mai" in f"{d.get('name', '')} {d.get('modelName', '')}".lower()
                )
            )
            for d in deps
        )
        if _supports_mai_realtime(account) and not has_deployed_mai_streaming:
            buckets["speechStreaming"].append(_option(
                "speechStreaming", "maiRealtime", 12 + priv_penalty,
                display=f"MAI-Transcribe-2-Streaming（{tag}）",
                detail=f"{account['kind']} · MAI Realtime WebSocket · 免部署",
                endpoint=_ai_foundry_endpoint(account), model="mai-transcribe-2-streaming",
                model_name="mai-transcribe-2-streaming",
                account=account, group="MAI 流式转写（免部署）",
                private_only=private_only,
                tags=["免部署"] + (["仅内网"] if private_only else []),
            ))
        if _supports_speech(account):
            speech_prio = (28 if account["kind"].lower() == "speechservices" else 30) + priv_penalty
            buckets["speechStreaming"].append(_option(
                "speechStreaming", "speechUniversalV2", speech_prio,
                display=f"Azure Speech 实时转写（{tag}）",
                detail=f"{account['kind']} · Universal v2 WebSocket · Entra ID",
                endpoint=endpoint, model="azure-speech-v2", model_name="azure-speech-v2",
                account=account, group="Azure Speech 原生服务（免部署）",
                private_only=private_only,
                tags=["仅内网"] if private_only else [],
            ))

        fast_tier = _fast_transcription_tier(account)
        if fast_tier == "enhanced":
            f_prio = (10 if account["kind"].lower() == "aiservices" else 12) + priv_penalty
            buckets["fastTranscription"].append(_option(
                "fastTranscription", "fastTranscription", f_prio,
                display=f"MAI-Transcribe-2.5 · 增强 2025-10-15（{tag}）",
                detail=f"{account['kind']} · Fast Transcription 2025-10-15（MAI-Transcribe-2.5）+ 自动语言识别 + 说话人分离",
                endpoint=endpoint, model="MAI-Transcribe-2.5", model_name="MAI-Transcribe-2.5",
                account=account, group="Azure Speech 增强（2025-10-15）",
                supports_diarization=True, private_only=private_only,
                tags=["说话人分离"] + (["仅内网"] if private_only else []),
            ))
        elif fast_tier == "standard":
            f_prio = (15 if account["kind"].lower() == "speechservices" else 16) + priv_penalty
            buckets["fastTranscription"].append(_option(
                "fastTranscription", "fastTranscriptionStandard", f_prio,
                display=f"Azure Speech 快速转录 · 标准 2024-11-15（{tag}）",
                detail=f"{account['kind']} · Fast Transcription 2024-11-15（标准）+ 说话人分离",
                endpoint=endpoint, model="", model_name="azure-speech-fast",
                account=account, group="Azure Speech 标准（2024-11-15）",
                supports_diarization=True, private_only=private_only,
                tags=["说话人分离"] + (["仅内网"] if private_only else []),
            ))
        deps = deployments_by_account.get(account["id"], [])
        # Count same modelName occurrences in this account to surface SKU differentiator
        model_counts: dict[str, int] = {}
        for dep in deps:
            state = str(dep.get("provisioningState") or "Succeeded").lower()
            sku_l = str(dep.get("skuName") or "").lower()
            if state in ("", "succeeded", "accepted", "updating") and "batch" not in sku_l:
                key = str(dep.get("modelName") or dep["name"]).lower()
                model_counts[key] = model_counts.get(key, 0) + 1

        for dep in deps:
            state = str(dep.get("provisioningState") or "Succeeded")
            sku_name = str(dep.get("skuName") or "")
            is_ready_non_batch = (
                state.lower() in ("", "succeeded", "accepted", "updating")
                and "batch" not in sku_name.lower()
            )
            if is_ready_non_batch:
                total_ready_deployments += 1

            matches, filtered = _evaluate_model(
                dep["name"],
                dep.get("modelName") or dep["name"],
                dep.get("modelFormat") or "",
                capabilities=dep.get("capabilities"),
                provisioning_state=state,
                sku_name=sku_name,
            )
            if filtered:
                reason, detail = filtered
                filtered_deployments.append({
                    "deploymentName": dep["name"],
                    "modelName": dep.get("modelName") or dep["name"],
                    "accountName": account["name"],
                    "skuName": sku_name,
                    "reason": reason,
                    "detail": detail,
                })
                continue

            vision = any(b == "aiVision" for b, _, _, _ in matches)
            model_name = dep.get("modelName") or dep["name"]
            show_sku = bool(sku_name) and model_counts.get(model_name.lower(), 0) > 1
            for bucket, wire, prio, supports_diar in matches:
                ep = _ai_foundry_endpoint(account) if wire == "maiRealtime" else endpoint
                base_label = (
                    dep["name"]
                    if dep["name"].lower() == model_name.lower()
                    else f"{dep['name']} [{model_name}]"
                )
                if show_sku:
                    base_label += f" · {sku_name}"
                label = f"{base_label}（{tag}）"

                if bucket == "speechStreaming":
                    group = "已部署流式模型（MAI / OpenAI）"
                elif bucket == "fastTranscription":
                    if wire == "fastTranscription":
                        group = "Azure Speech 增强（2025-10-15）"
                    elif supports_diar:
                        group = "OpenAI Audio（支持说话人分离）"
                    else:
                        group = "OpenAI Audio（无说话人分离）"
                elif wire == "anthropic":
                    group = "Anthropic Claude（/anthropic/v1/messages）"
                else:
                    group = f"{dep.get('modelFormat') or 'OpenAI'} Chat"

                tags: list[str] = []
                if supports_diar is True:
                    tags.append("说话人分离")
                elif supports_diar is False:
                    tags.append("无说话人分离")
                if sku_name and show_sku:
                    tags.append(sku_name)
                if private_only:
                    tags.append("仅内网")

                detail_parts = [account["kind"], dep.get("modelFormat") or "", _WIRE_NOTES.get(wire, wire)]
                if sku_name:
                    detail_parts.append(sku_name)
                detail = " · ".join(x for x in detail_parts if x)

                buckets[bucket].append(_option(
                    bucket, wire, prio + priv_penalty,
                    display=label, detail=detail, endpoint=ep,
                    model=dep["name"], model_name=model_name,
                    account=account, vision=vision, group=group,
                    sku_name=sku_name, supports_diarization=supports_diar,
                    private_only=private_only, tags=tags,
                ))

    translator_candidates.sort(key=lambda x: x[0])
    translator_ep = translator_candidates[0][1] if translator_candidates else None

    return _finish(
        buckets,
        len(accounts),
        total_ready_deployments,
        translator_endpoint=translator_ep,
        filtered_deployments=filtered_deployments,
        skipped_accounts=skipped_accounts,
        rbac_warnings=rbac_warnings,
    )


def gateway_base(endpoint: str) -> str:
    """Same normalisation as the Mac ``Connection.normalize``: scheme, no trailing ``/`` or ``/v1``."""
    text = (endpoint or "").strip()
    if not text:
        return ""
    if "://" not in text:
        text = "https://" + text
    text = text.rstrip("/")
    for suffix in ("/chat/completions", "/messages", "/audio/transcriptions", "/audio/fast-transcriptions"):
        if text.endswith(suffix):
            text = text[: -len(suffix)]
            break
    for suffix in ("/openai/v1", "/v1"):
        if text.endswith(suffix):
            text = text[: -len(suffix)]
            break
    return text.rstrip("/")


def classify_gateway(endpoint: str, models: list[str]) -> dict[str, Any]:
    base = gateway_base(endpoint)
    buckets: dict[str, list[dict[str, Any]]] = {b: [] for b in BUCKETS}
    filtered: list[dict[str, Any]] = []
    for model in models:
        model = str(model or "").strip()
        if not model:
            continue
        matches, filt = _evaluate_model(model, model, "")
        if filt:
            reason, detail = filt
            filtered.append({
                "deploymentName": model,
                "modelName": model,
                "accountName": "gateway",
                "skuName": "",
                "reason": reason,
                "detail": detail,
            })
            continue
        vision = any(b == "aiVision" for b, _, _, _ in matches)
        for bucket, wire, prio, supports_diar in matches:
            buckets[bucket].append(_option(
                bucket, wire, prio,
                display=model, detail="网关 · " + _WIRE_NOTES.get(wire, wire),
                endpoint=base, model=model, model_name=model, vision=vision,
                supports_diarization=supports_diar,
            ))
    return _finish(buckets, 1 if base else 0, len(models), filtered_deployments=filtered)


def gateway_models(endpoint: str, key: str, timeout: float = 10) -> list[str]:
    base = gateway_base(endpoint)
    parsed = urllib.parse.urlparse(base)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise PermanentError("请先填写有效的网关地址")
    request = urllib.request.Request(base + "/v1/models",
                                     headers={"Authorization": f"Bearer {key.strip()}"}, method="GET")
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            payload = json.loads(response.read().decode("utf-8") or "{}")
    except urllib.error.HTTPError as exc:
        if exc.code in (401, 403):
            raise PermanentError(f"Key 不对或没有权限（HTTP {exc.code}）") from exc
        if exc.code == 404:
            raise PermanentError("找不到 /v1/models（地址填对了吗？）") from exc
        raise RetryableError(f"网关返回 HTTP {exc.code}") from exc
    except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
        raise RetryableError("连不上网关，请检查地址和网络") from exc
    ids = [str(m.get("id")) for m in (payload.get("data") or []) if isinstance(m, Mapping) and m.get("id")]
    if not ids:
        raise PermanentError("连上了，但返回的不是模型列表（地址填对了吗？）")
    return sorted(set(ids))


# ------------------------------------------------------------------- apply


def _check(option: Any, bucket: str) -> dict[str, Any] | None:
    if option is None:
        return None
    if not isinstance(option, Mapping):
        raise ValueError(f"{bucket}: option must be an object")
    wire = str(option.get("wireFormat") or "")
    if wire not in _WINDOWS_WIRES[bucket]:
        raise ValueError(f"{bucket}: {wire or '?'} is not supported on Windows")
    endpoint = str(option.get("endpoint") or "").strip().rstrip("/")
    parsed = urllib.parse.urlparse(endpoint)
    if parsed.scheme != "https" and not (parsed.scheme == "http" and parsed.hostname in ("127.0.0.1", "localhost")):
        raise ValueError(f"{bucket}: endpoint must be https")
    if not parsed.hostname or parsed.query or parsed.fragment:
        raise ValueError(f"{bucket}: endpoint is invalid")
    model = str(option.get("model") or "").strip()
    if len(model) > 200 or any(c in model for c in "/?#\\ "):
        raise ValueError(f"{bucket}: model is invalid")
    region = str(option.get("location") or "").strip().lower()
    if region and not _REGION.fullmatch(region):
        raise ValueError(f"{bucket}: location is invalid")
    return {"endpoint": endpoint, "model": model, "wire": wire, "region": region,
            "modelName": str(option.get("modelName") or model)}


def selection_update(scope: str, selections: Mapping[str, Any]) -> tuple[dict[str, Any], list[str]]:
    """Picks → ``(config update, providers needing the gateway key)``.

    ``scope`` is ``azure`` (Entra ID tokens from ``az``) or ``gateway`` (one
    Bearer key, written by the caller into every provider listed).
    """
    if scope not in ("azure", "gateway"):
        raise ValueError("scope must be azure or gateway")
    if not isinstance(selections, Mapping):
        raise ValueError("selections must be an object")
    unknown = set(selections) - set(BUCKETS)
    if unknown:
        raise ValueError(f"unknown bucket: {sorted(unknown)[0]}")
    picks = {b: _check(selections.get(b), b) for b in BUCKETS}
    if not any(picks.values()):
        raise ValueError("nothing selected")
    azure = scope == "azure"
    auth: dict[str, Any] = {"auth_mode": "aad" if azure else "api_key"}
    update: dict[str, Any] = {}
    keyed: list[str] = []

    fast = picks["fastTranscription"]
    if fast:
        if fast["wire"] in ("fastTranscription", "fastTranscriptionStandard"):
            section = {"endpoint": fast["endpoint"], **auth}
            if azure:
                # Direct Azure Speech supports MAI-Transcribe-2.5 via enhancedMode
                # when model is set to "MAI-Transcribe-2.5" on /speechtotext/transcriptions:transcribe.
                if fast["wire"] == "fastTranscriptionStandard":
                    section.update(
                        api_path="/speechtotext/transcriptions:transcribe",
                        model="",
                        api_version="2024-11-15",
                    )
                else:
                    section.update(
                        api_path="/speechtotext/transcriptions:transcribe",
                        model=fast["model"] if fast["model"].lower().startswith("mai-transcribe") else "",
                        api_version="2025-10-15",
                    )
                if fast["region"]:
                    section["region"] = fast["region"]
            else:
                section.update(api_path="/v1/audio/fast-transcriptions", model=fast["model"])
            update["azure_speech"] = section
            update["provider"] = "azure_speech"
            keyed.append("azure_speech")
        elif azure:
            update["aoai_transcription"] = {"endpoint": fast["endpoint"], "deployment": fast["model"],
                                            "model": fast["modelName"], **auth}
            update["provider"] = "aoai_transcription"
        else:
            update["litellm_speech"] = {
                "endpoint": fast["endpoint"] + "/v1/audio/transcriptions", "model": fast["model"],
                "response_format": "diarized_json" if "diariz" in fast["model"].lower() else "json", **auth}
            update["provider"] = "litellm_speech"
            keyed.append("litellm_speech")

    streaming = picks["speechStreaming"]
    if streaming:
        section = update.setdefault("azure_speech", {})
        if section.get("endpoint") != streaming["endpoint"]:
            if "endpoint" in section:
                section["token_endpoint"] = streaming["endpoint"]
            else:
                section.update(endpoint=streaming["endpoint"], token_endpoint="", **auth)
                if azure:
                    section.setdefault("api_path", "/speechtotext/transcriptions:transcribe")
                    section.setdefault("model", "")
        else:
            section["token_endpoint"] = ""
        if streaming["region"]:
            section["region"] = streaming["region"]

    text = picks["aiText"] or picks["aiVision"]
    if text:
        if azure:
            path = "/anthropic/v1/messages" if text["wire"] == "anthropic" else "/openai/v1/chat/completions"
        else:
            path = "/v1/messages" if text["wire"] == "anthropic" else "/v1/chat/completions"
        update["ai_draft"] = {"enabled": True, "endpoint": text["endpoint"] + path, "model": text["model"], **auth}
        keyed.append("ai_draft")
    return update, (keyed if not azure else [])
