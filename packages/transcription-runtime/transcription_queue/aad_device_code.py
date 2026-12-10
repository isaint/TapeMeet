"""Device-code sign-in, so desktop auth does not require the Azure CLI.

Until now `auth_mode: "aad"` meant shelling out to ``az account get-access-token``.
That is a real blocker rather than an inconvenience: it requires the user to
install the Azure CLI, keep it logged in, and keep its tenant selection
pointing at the right place. None of that is a desktop sign-in story, and a
user who has never opened a terminal cannot follow it.

The device code flow is the OAuth2 grant designed for exactly this shape --
a public client with no secret it could keep, on a machine where opening a
browser and typing a code is acceptable. It is implemented here against the
Microsoft identity platform's endpoints directly rather than through MSAL: the
flow is three HTTP calls, and taking a dependency this runtime cannot install
offline would trade a hard blocker for a different hard blocker.

Two properties matter more than the flow itself.

*A background job never waits for a human.* Minting the first token needs
someone to visit a URL and type a code. A transcription worker cannot block on
that, so `DeviceCodeTokenSource.get` only ever uses a cached access token or a
stored refresh token, and raises a distinguishable "sign in first" error
otherwise. Starting the interactive half is a separate, explicit call.

*Refresh is handled, not assumed.* Access tokens last about an hour; the
refresh token is what keeps a signed-in user signed in across restarts, so it
is persisted in the OS credential store -- the same vetted backends the voice
store uses, never a file this process writes itself.
"""

from __future__ import annotations

import base64
import json
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Mapping

from .core import ProviderError
from .voice_store import default_key_backend

#: Azure Speech's data plane. Distinct from the Foundry/OpenAI scope below and
#: not interchangeable with it: a token minted for one is rejected by the
#: other, and the resulting 401 says nothing about which of the two was wrong.
SPEECH_SCOPE = "https://cognitiveservices.azure.com/.default"
#: Azure AI Foundry (realtime, chat completions).
FOUNDRY_SCOPE = "https://ai.azure.com/.default"

DEFAULT_SCOPES = {
    "azure_speech": SPEECH_SCOPE,
    "aoai_transcription": FOUNDRY_SCOPE,
    "litellm_speech": FOUNDRY_SCOPE,
    "ai_draft": FOUNDRY_SCOPE,
}

DEFAULT_AUTHORITY = "https://login.microsoftonline.com"
#: "organizations" rather than "common": a personal Microsoft account cannot
#: hold a Cognitive Services RBAC role, so letting one through only moves the
#: failure to an unexplained 403 at the data plane.
DEFAULT_TENANT = "organizations"

#: The refresh token is stored under one service so a user can find and delete
#: it, and per (tenant, client, scope) so two configured resources do not
#: overwrite each other's sign-in.
KEYCHAIN_SERVICE = "com.aimeetings.aad-device-code"

#: Refresh this long before expiry so a request starting just under the wire
#: does not race it.
REFRESH_SKEW_SECONDS = 300.0
#: Used when a token carries no readable `exp`; degrades to "refresh more
#: often", never to "serve an expired token forever".
FALLBACK_TTL_SECONDS = 900.0


class DeviceCodeError(ProviderError):
    """A device-code failure with a stable code the API layer can branch on.

    A `ProviderError` carrying `contract_code="auth"`, not a bare `Exception`.
    Two things depend on that and both fail silently without it:
    `core.auth_headers` catches `ProviderError` to guarantee that every
    credential failure reaches the journal labelled `auth` -- an operator who
    reads `auth` opens the settings pane, and one who reads `internal` goes
    looking for a bug in this build. And `run_summary_job` retries anything it
    cannot classify, so an unlabelled sign-in failure would burn the entire
    exponential-backoff budget and land on `dead` while the real fix was for the
    user to log in.
    """

    retryable = False

    def __init__(self, code: str, message: str, *, zh_hint: str = ""):
        super().__init__(message, code="auth")
        self.code = code
        self.zh_hint = zh_hint


class SignInRequired(DeviceCodeError):
    """No usable credential. The user must complete a sign-in first.

    Its own type because it is the one failure that is not a fault: it is the
    expected state before first sign-in and after a refresh token is revoked,
    and a worker must be able to tell it apart from "the tenant said no".
    """

    def __init__(self, message: str = "device-code sign-in required"):
        super().__init__(
            "sign_in_required", message,
            zh_hint="需要先完成设备码登录：设置 → 账号 → 使用设备码登录。",
        )


def _post_form(url: str, fields: Mapping[str, str], timeout: float) -> dict[str, Any]:
    """POST a form and return the parsed body, for success *and* error codes.

    The token endpoint reports a pending device-code poll as HTTP 400 with a
    meaningful ``error`` field, so an error body has to be read rather than
    collapsed into the status code.
    """
    body = urllib.parse.urlencode(fields).encode("utf-8")
    request = urllib.request.Request(
        url, data=body, method="POST",
        headers={"Content-Type": "application/x-www-form-urlencoded"},
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return json.loads(response.read().decode("utf-8", "replace"))
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8", "replace")[:2000]
        try:
            parsed = json.loads(raw)
        except json.JSONDecodeError:
            raise DeviceCodeError(
                "identity_http_error",
                f"identity endpoint returned HTTP {exc.code}") from exc
        if isinstance(parsed, dict):
            return parsed
        raise DeviceCodeError(
            "identity_http_error",
            f"identity endpoint returned HTTP {exc.code}") from exc
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise DeviceCodeError("network", f"identity endpoint unreachable: {exc}") from exc
    except json.JSONDecodeError as exc:
        raise DeviceCodeError(
            "identity_invalid_json", "identity endpoint returned invalid JSON") from exc


def jwt_expiry(token: str) -> float | None:
    """The ``exp`` claim of a JWT in epoch seconds, or ``None``.

    The token is treated as opaque when it cannot be parsed. A format change
    must degrade to refreshing more often, never to trusting a stale token.
    """
    parts = token.split(".")
    if len(parts) != 3:
        return None
    payload = parts[1] + "=" * (-len(parts[1]) % 4)
    try:
        claims = json.loads(base64.urlsafe_b64decode(payload.encode("ascii")))
    except Exception:
        return None
    if not isinstance(claims, dict):
        return None
    exp = claims.get("exp")
    return float(exp) if isinstance(exp, (int, float)) and exp > 0 else None


class DeviceCodeTokenSource:
    """Access tokens for one (tenant, client, scope), refreshed as needed."""

    #: Process-wide, keyed by identity, because callers construct a fresh
    #: source per request. Two resources with different scopes must never share
    #: an entry -- that is how a Speech call ends up presenting a Foundry token.
    _cache: dict[tuple[str, str, str], tuple[str, float]] = {}
    _lock = threading.Lock()

    def __init__(self, config: Mapping[str, Any], provider: str = "",
                 backend: Any = None):
        self.config = dict(config)
        self.provider = provider
        self._backend = backend
        self.authority = str(
            self.config.get("aad_authority") or DEFAULT_AUTHORITY).rstrip("/")
        self.tenant = str(self.config.get("aad_tenant") or DEFAULT_TENANT)
        self.client_id = str(self.config.get("aad_client_id") or "").strip()
        self.scope = str(
            self.config.get("aad_scope")
            or DEFAULT_SCOPES.get(provider, FOUNDRY_SCOPE)
        )
        self.timeout = float(self.config.get("token_timeout_seconds", 30))

    # --- identity -----------------------------------------------------------

    @property
    def identity(self) -> tuple[str, str, str]:
        return (self.tenant, self.client_id, self.scope)

    @property
    def account_key(self) -> str:
        return f"{self.tenant}|{self.client_id}|{self.scope}"

    def _require_client_id(self) -> str:
        if not self.client_id:
            raise DeviceCodeError(
                "missing_client_id",
                "aad_client_id is required for device-code sign-in",
                zh_hint="设备码登录需要在配置里填写 aad_client_id（应用注册的客户端 ID）。",
            )
        return self.client_id

    def _endpoint(self, leaf: str) -> str:
        return f"{self.authority}/{self.tenant}/oauth2/v2.0/{leaf}"

    # --- refresh-token storage ---------------------------------------------

    def _store(self):
        if self._backend is None:
            self._backend = default_key_backend()
        return self._backend

    def _read_refresh_token(self) -> str:
        backend = self._store()
        if backend is None:
            return ""
        try:
            return backend.get_secret(KEYCHAIN_SERVICE, self.account_key) or ""
        except Exception:
            # An unreadable credential store is indistinguishable from "not
            # signed in" from here, and the recovery is the same: sign in.
            return ""

    def _write_refresh_token(self, token: str) -> None:
        backend = self._store()
        if backend is None:
            raise DeviceCodeError(
                "no_credential_store",
                "no vetted OS credential store is available",
                zh_hint="系统没有可信的凭据存储，无法保存登录状态。",
            )
        backend.set_secret(KEYCHAIN_SERVICE, self.account_key, token)

    def forget(self) -> bool:
        """Drop the stored sign-in. Signing out has to actually sign out."""
        with self._lock:
            self._cache.pop(self.identity, None)
        backend = self._store()
        if backend is None:
            return False
        try:
            return bool(backend.delete_secret(KEYCHAIN_SERVICE, self.account_key))
        except Exception:
            return False

    @classmethod
    def reset_cache(cls) -> None:
        with cls._lock:
            cls._cache.clear()

    # --- interactive half ---------------------------------------------------

    def begin_sign_in(self) -> dict[str, Any]:
        """Ask for a device code. Returns what the user has to be shown.

        Separate from :meth:`get` because it needs a human. Folding it into the
        token path would make a background transcription silently hang waiting
        for someone to open a browser.
        """
        client_id = self._require_client_id()
        # `offline_access` is what makes a refresh token come back at all;
        # without it the user is signed out again in an hour and the flow
        # appears to work right up until it doesn't.
        response = _post_form(
            self._endpoint("devicecode"),
            {"client_id": client_id, "scope": f"{self.scope} offline_access"},
            self.timeout,
        )
        if "device_code" not in response:
            raise DeviceCodeError(
                str(response.get("error") or "device_code_failed"),
                str(response.get("error_description") or "device code request failed"),
            )
        return {
            "device_code": response["device_code"],
            "user_code": response.get("user_code", ""),
            "verification_uri": response.get("verification_uri", ""),
            "expires_in": int(response.get("expires_in", 900)),
            "interval": max(1, int(response.get("interval", 5))),
            "message": response.get("message", ""),
        }

    def poll_sign_in(self, device_code: str) -> dict[str, Any]:
        """One poll of the token endpoint. Never sleeps, never loops.

        The caller owns the waiting, so a UI can show progress and a user can
        cancel. A blocking loop here would be untestable without real sleeps
        and unkillable from the API layer.
        """
        client_id = self._require_client_id()
        response = _post_form(
            self._endpoint("token"),
            {
                "grant_type": "urn:ietf:params:oauth:grant-type:device_code",
                "client_id": client_id,
                "device_code": device_code,
            },
            self.timeout,
        )
        error = response.get("error")
        if error in ("authorization_pending", "slow_down"):
            return {"state": "pending", "error": error}
        if error:
            return {
                "state": "failed",
                "error": str(error),
                "detail": str(response.get("error_description") or "")[:500],
            }
        self._accept_token_response(response)
        return {"state": "signed_in"}

    # --- non-interactive half ----------------------------------------------

    def _accept_token_response(self, response: Mapping[str, Any]) -> str:
        access = response.get("access_token")
        if not isinstance(access, str) or not access:
            raise DeviceCodeError(
                "no_access_token", "identity response carried no access token")
        expires_at = jwt_expiry(access)
        if expires_at is None:
            expires_in = response.get("expires_in")
            ttl = (float(expires_in)
                   if isinstance(expires_in, (int, float)) and expires_in > 0
                   else FALLBACK_TTL_SECONDS)
            expires_at = time.time() + ttl
        refresh = response.get("refresh_token")
        if isinstance(refresh, str) and refresh:
            self._write_refresh_token(refresh)
        with self._lock:
            self._cache[self.identity] = (access, expires_at)
        return access

    def _redeem_refresh_token(self) -> str:
        refresh = self._read_refresh_token()
        if not refresh:
            raise SignInRequired()
        response = _post_form(
            self._endpoint("token"),
            {
                "grant_type": "refresh_token",
                "client_id": self._require_client_id(),
                "refresh_token": refresh,
                "scope": f"{self.scope} offline_access",
            },
            self.timeout,
        )
        error = response.get("error")
        if error:
            if error in ("invalid_grant", "interaction_required",
                         "consent_required", "invalid_client"):
                # The stored token is dead. Leaving it would make every later
                # attempt repeat a call that cannot succeed, and would report
                # "signed in" in the settings panel while nothing works.
                self.forget()
                raise SignInRequired(
                    f"stored sign-in is no longer valid ({error})")
            raise DeviceCodeError(
                str(error),
                str(response.get("error_description") or "token refresh failed")[:500],
            )
        return self._accept_token_response(response)

    def get(self, force_refresh: bool = False) -> str:
        """A valid access token, or ``SignInRequired``.

        Never interactive. ``force_refresh`` skips the cache so the credential
        health probe answers "can I mint a token right now", which a cached
        token would turn into "could I, an hour ago".
        """
        if not force_refresh:
            with self._lock:
                cached = self._cache.get(self.identity)
            if cached is not None and time.time() < cached[1] - REFRESH_SKEW_SECONDS:
                return cached[0]
        return self._redeem_refresh_token()

    def signed_in(self) -> bool:
        """Whether a sign-in is stored. Does not prove it still works."""
        return bool(self._read_refresh_token())


__all__ = [
    "DEFAULT_AUTHORITY",
    "DEFAULT_SCOPES",
    "DEFAULT_TENANT",
    "DeviceCodeError",
    "DeviceCodeTokenSource",
    "FOUNDRY_SCOPE",
    "KEYCHAIN_SERVICE",
    "SPEECH_SCOPE",
    "SignInRequired",
    "jwt_expiry",
]
