"""Connection discovery shared with the macOS app (``RecorderCore/AzureResourceDiscovery.swift``).

Two first-class ways to connect, same as the Mac "连接" tab:

1. **Azure CLI (Entra ID / AAD)** — no API key. ``az login`` once, pick a
   subscription, and the Cognitive Services / AI Foundry / OpenAI / Speech
   resources plus their model deployments are discovered over ARM.
2. **API gateway (key)** — an OpenAI-compatible gateway; ``GET /v1/models`` is
   classified into the same buckets.

Everything found is sorted into four capability buckets (``speechStreaming``,
``fastTranscription``, ``aiText``, ``aiVision``) with the same heuristics and
priorities as the Mac, then :func:`selection_update` turns the user's picks into
one whitelisted config update for this runtime. Tokens and keys never leave the
process: responses carry endpoints, names and model ids only.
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

#: (argv, timeout) -> (exit code, stdout, stderr)
Runner = Callable[[list[str], float], tuple[int, str, str]]
#: (url, bearer token) -> (HTTP status, parsed JSON or None)
Fetcher = Callable[[str, str], tuple[int, Any]]

_SUBSCRIPTION_ID = re.compile(r"^[0-9a-fA-F-]{8,64}$")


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


def canonical_endpoint(account: Mapping[str, Any]) -> str:
    """Resource base URL; AAD needs the custom sub-domain, never the regional host."""
    endpoint = str(account.get("endpoint") or "").strip().rstrip("/")
    custom = str(account.get("customSubDomainName") or "").strip()
    if custom and (not endpoint or ".api.cognitive.microsoft.com" in endpoint):
        return f"https://{custom}.cognitiveservices.azure.com"
    return endpoint


def parse_accounts(payload: Any) -> list[dict[str, Any]]:
    values = payload.get("value") if isinstance(payload, Mapping) else None
    accounts = []
    for item in values if isinstance(values, list) else []:
        if not isinstance(item, Mapping) or not item.get("id") or not item.get("name"):
            continue
        props = item.get("properties") if isinstance(item.get("properties"), Mapping) else {}
        accounts.append({
            "id": str(item["id"]),
            "name": str(item["name"]),
            "kind": str(item.get("kind") or ""),
            "location": str(item.get("location") or ""),
            "endpoint": str(props.get("endpoint") or ""),
            "customSubDomainName": str(props.get("customSubDomainName") or ""),
        })
    return accounts


def parse_deployments(payload: Any) -> list[dict[str, Any]]:
    values = payload.get("value") if isinstance(payload, Mapping) else None
    deployments = []
    for item in values if isinstance(values, list) else []:
        if not isinstance(item, Mapping) or not item.get("name"):
            continue
        props = item.get("properties") if isinstance(item.get("properties"), Mapping) else {}
        model = props.get("model") if isinstance(props.get("model"), Mapping) else {}
        state = str(props.get("provisioningState") or "Succeeded").lower()
        if state not in ("", "succeeded", "accepted", "updating"):
            continue
        sku = item.get("sku") if isinstance(item.get("sku"), Mapping) else {}
        # Batch SKUs (GlobalBatch / DataZoneBatch) only take /batches jobs: a live
        # summary or caption call against them fails, so they are never offered.
        if "batch" in str(sku.get("name") or "").lower():
            continue
        deployments.append({
            "name": str(item["name"]),
            "modelName": str(model.get("name") or item["name"]),
            "modelFormat": str(model.get("format") or ""),
        })
    return deployments


def _supports_deployments(account: Mapping[str, Any]) -> bool:
    return account["kind"].lower() in ("aiservices", "openai", "cognitiveservices")


def _supports_speech(account: Mapping[str, Any]) -> bool:
    return (account["kind"].lower() in ("speechservices", "aiservices", "cognitiveservices")
            and bool(canonical_endpoint(account)))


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
    code, payload = fetcher(
        f"{ARM_BASE}/subscriptions/{sub}/providers/Microsoft.CognitiveServices/accounts"
        f"?api-version={ARM_API_VERSION}", token)
    if code in (401, 403):
        raise PermanentError(f"没有权限列出资源（HTTP {code}）：需要订阅或资源组的 Reader 角色")
    if code != 200:
        raise RetryableError(f"查询 Cognitive Services 资源失败（HTTP {code or '网络错误'}）")
    accounts = parse_accounts(payload)

    def deployments_of(account: Mapping[str, Any]) -> tuple[str, list[dict[str, Any]]]:
        rg = resource_group(account["id"])
        if not rg or not _supports_deployments(account):
            return account["id"], []
        url = (f"{ARM_BASE}/subscriptions/{sub}/resourceGroups/{urllib.parse.quote(rg, safe='')}"
               f"/providers/Microsoft.CognitiveServices/accounts/"
               f"{urllib.parse.quote(account['name'], safe='')}/deployments?api-version={ARM_API_VERSION}")
        status, body = fetcher(url, token)
        return account["id"], parse_deployments(body) if status == 200 else []

    by_account: dict[str, list[dict[str, Any]]] = {}
    if accounts:
        with ThreadPoolExecutor(max_workers=min(8, len(accounts))) as pool:
            for account_id, deps in pool.map(deployments_of, accounts):
                by_account[account_id] = deps
    catalog = classify_azure(accounts, by_account)
    catalog["subscriptionId"] = subscription_id
    return catalog


# ------------------------------------------------------------------- classification

_EXCLUDED = (
    "embedding", "embed-", "text-embedding", "ada-002", "bge-",
    "dall-e", "gpt-image", "flux", "stable-diffusion", "sdxl", "imagen",
    "sora", "veo",
    "tts", "text-to-speech", "audio-preview", "gpt-4o-audio",
    "moderation", "rerank", "content-safety", "document-intelligence",
    "computer-vision", "text-davinci", "babbage", "davinci", "curie",
)
_CHAT_HINTS = (
    "claude", "gpt-4", "gpt-5", "gpt-6", "gpt-3.5", "gpt-35", "gpt-oss",
    "o1", "o3", "o4",
    "deepseek", "kimi", "mistral", "ministral", "codestral", "pixtral",
    "phi-", "phi3", "phi4", "llama", "grok", "mai-thinking", "mai-ds", "mai-1", "mai-2",
    "gemini", "qwen", "command-", "jamba", "cohere", "moonshot",
)
_CHAT_FORMATS = ("anthropic", "openai", "deepseek", "mistral", "meta", "xai", "moonshot", "cohere", "google")


def _is_vision(n: str, fmt: str) -> bool:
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
    return any(k in n for k in ("pixtral", "-vl", "grok-2-vision", "grok-4"))


def _text_priority(n: str, anthropic: bool) -> int:
    if "claude-sonnet" in n:
        return 10
    if "claude-opus" in n:
        return 12
    if any(k in n for k in ("gpt-5.4", "gpt-5-4", "gpt-6")):
        return 15
    if "gpt-5" in n:
        return 18
    if any(k in n for k in ("gpt-4.1", "gpt-4-1", "gpt-4o")):
        return 20
    if "claude-haiku" in n:
        return 22
    if anthropic:
        return 24
    if any(k in n for k in ("deepseek", "kimi", "gemini")):
        return 28
    return 35


def _vision_priority(n: str) -> int:
    if "claude-sonnet" in n:
        return 10
    if any(k in n for k in ("gpt-5.4", "gpt-5-4", "gpt-6")):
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


def classify_model(model_id: str, model_name: str = "", fmt: str = "") -> list[tuple[str, str, int]]:
    """``[(bucket, wireFormat, priority)]`` for one deployment / gateway model id."""
    n = f"{model_id} {model_name or model_id}".lower()
    fmt = fmt.lower()
    if any(k in n for k in _EXCLUDED):
        return []
    mai = "mai-transcribe" in n or "mai_transcribe" in n
    if mai and "stream" in n:
        return [("speechStreaming", "maiRealtime", 5 if ("2.5" in n or "2-5" in n) else 8)]
    if "gpt-live-transcribe" in n or ("realtime" in n and any(k in n for k in ("gpt", "whisper", "transcribe"))):
        prio = 18 if "whisper" in n else 22 if "live-transcribe" in n else 25
        return [("speechStreaming", "openaiRealtime", prio)]
    if not any(k in n for k in ("stream", "realtime", "live-transcribe")) and (
            mai or "transcribe" in n or "whisper" in n):
        if "mai-transcribe-2.5" in n or "mai-transcribe-2-5" in n:
            prio = 8
        elif mai:
            prio = 14
        elif "diarize" in n:
            prio = 18
        elif "transcribe" in n:
            prio = 22
        else:
            prio = 28
        return [("fastTranscription", "fastTranscription" if mai else "openaiAudio", prio)]
    if not (any(k in n for k in _CHAT_HINTS) or any(k in fmt for k in _CHAT_FORMATS)):
        return []
    anthropic = "claude" in n or "anthropic" in fmt
    wire = "anthropic" if anthropic else "openai"
    # Same family, smaller tier: prefer the full model when both are deployed.
    tier = 3 if re.search(r"[-_](mini|nano)(?![a-z0-9])", n) else 0
    if re.search(r"(^|[-_ ])batch($|[-_ ])", n):
        return []
    matches = [("aiText", wire, _text_priority(n, anthropic) + tier)]
    if _is_vision(n, fmt):
        matches.append(("aiVision", wire, _vision_priority(n) + tier))
    return matches


_WIRE_NOTES = {
    "anthropic": "Anthropic Messages",
    "openai": "OpenAI Chat",
    "speechUniversalV2": "Speech Universal v2",
    "maiRealtime": "MAI Realtime WebSocket",
    "openaiRealtime": "OpenAI Realtime WebSocket",
    "fastTranscription": "Fast Transcription + 说话人分离",
    "openaiAudio": "Audio Transcriptions",
}

#: Wire formats this Windows build can drive per bucket. Windows live captions
#: speak the Azure Speech WebSocket only; the rest are listed but flagged.
_WINDOWS_WIRES = {
    "speechStreaming": {"speechUniversalV2"},
    "fastTranscription": {"fastTranscription", "openaiAudio"},
    "aiText": {"openai", "anthropic"},
    "aiVision": {"openai", "anthropic"},
}


def _option(bucket: str, wire: str, priority: int, *, display: str, detail: str, endpoint: str,
            model: str, model_name: str, account: Mapping[str, Any] | None = None,
            vision: bool = False) -> dict[str, Any]:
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
    }


def _finish(buckets: dict[str, list[dict[str, Any]]], accounts: int, deployments: int) -> dict[str, Any]:
    out: dict[str, Any] = {"accountCount": accounts, "deploymentCount": deployments}
    for bucket in BUCKETS:
        seen: set[str] = set()
        unique = [o for o in buckets[bucket] if not (o["id"] in seen or seen.add(o["id"]))]
        unique.sort(key=lambda o: (not o["supportedOnWindows"], o["priority"], o["displayName"].lower()))
        out[bucket] = unique
    out["recommended"] = {
        bucket: next((o["id"] for o in out[bucket] if o["supportedOnWindows"]), None) for bucket in BUCKETS
    }
    return out


def classify_azure(accounts: list[dict[str, Any]],
                   deployments_by_account: Mapping[str, list[dict[str, Any]]]) -> dict[str, Any]:
    buckets: dict[str, list[dict[str, Any]]] = {b: [] for b in BUCKETS}
    total = 0
    for account in accounts:
        endpoint = canonical_endpoint(account)
        if not endpoint:
            continue
        loc = account["location"]
        tag = account["name"] if (not loc or loc.lower() in account["name"].lower()) else f"{account['name']} · {loc}"
        if _supports_speech(account):
            speech_prio = 28 if account["kind"].lower() == "speechservices" else 30
            buckets["speechStreaming"].append(_option(
                "speechStreaming", "speechUniversalV2", speech_prio,
                display=f"Azure Speech 实时转写（{tag}）",
                detail=f"{account['kind']} · Universal v2 WebSocket · Entra ID",
                endpoint=endpoint, model="azure-speech-v2", model_name="azure-speech-v2", account=account))
            buckets["fastTranscription"].append(_option(
                "fastTranscription", "fastTranscription", 10 if account["kind"].lower() == "aiservices" else 12,
                display=f"MAI-Transcribe-2.5（{tag}）",
                detail=f"{account['kind']} · Fast Transcription Enhanced Mode + 自动语言识别 + 说话人分离",
                endpoint=endpoint, model="MAI-Transcribe-2.5", model_name="MAI-Transcribe-2.5", account=account))
        deps = deployments_by_account.get(account["id"], [])
        total += len(deps)
        for dep in deps:
            matches = classify_model(dep["name"], dep["modelName"], dep["modelFormat"])
            vision = any(b == "aiVision" for b, _, _ in matches)
            for bucket, wire, prio in matches:
                label = (f"{dep['name']}（{tag}）" if dep["name"].lower() == dep["modelName"].lower()
                         else f"{dep['name']} [{dep['modelName']}]（{tag}）")
                detail = " · ".join(x for x in (account["kind"], dep["modelFormat"], _WIRE_NOTES[wire]) if x)
                buckets[bucket].append(_option(
                    bucket, wire, prio, display=label, detail=detail, endpoint=endpoint,
                    model=dep["name"], model_name=dep["modelName"], account=account, vision=vision))
    return _finish(buckets, len(accounts), total)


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
    for model in models:
        model = str(model or "").strip()
        if not model:
            continue
        matches = classify_model(model, model, "")
        vision = any(b == "aiVision" for b, _, _ in matches)
        for bucket, wire, prio in matches:
            buckets[bucket].append(_option(
                bucket, wire, prio, display=model, detail="网关 · " + _WIRE_NOTES[wire],
                endpoint=base, model=model, model_name=model, vision=vision))
    return _finish(buckets, 1 if base else 0, len(models))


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


_REGION = re.compile(r"^[a-z0-9]{2,40}$")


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
    # AAD uses the runtime's default `az account get-access-token` command for
    # cognitiveservices.azure.com; a custom token_command already in config is kept.
    auth: dict[str, Any] = {"auth_mode": "aad" if azure else "api_key"}
    update: dict[str, Any] = {}
    keyed: list[str] = []

    fast = picks["fastTranscription"]
    if fast:
        if fast["wire"] == "fastTranscription":
            section = {"endpoint": fast["endpoint"], **auth}
            if azure:
                # Direct Azure Speech supports MAI-Transcribe-2.5 via enhancedMode
                # when model is set to "MAI-Transcribe-2.5" on /speechtotext/transcriptions:transcribe.
                section.update(
                    api_path="/speechtotext/transcriptions:transcribe",
                    model=fast["model"] if fast["model"].lower().startswith("mai-transcribe") else "",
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
        # Live captions mint their WebSocket token from azure_speech. When the
        # batch transcription lives elsewhere, point only the token host here.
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
