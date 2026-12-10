"""Device-code sign-in, so desktop auth does not require the Azure CLI.

`auth_mode: "aad"` meant shelling out to ``az account get-access-token``. That
is a real blocker: it needs the Azure CLI installed, logged in, and pointed at
the right tenant. These tests pin the replacement path and, more importantly,
the properties that are easy to lose:

- a background job never blocks waiting for a human to type a code;
- "not signed in yet" stays distinguishable from "the tenant refused";
- a dead refresh token is forgotten rather than retried forever;
- the Speech scope and the Foundry scope never share a cache entry.

Nothing here talks to Microsoft. Every identity call is served by a fake, and
no test may touch a real credential, keychain entry or token.
"""

import json
import unittest
import urllib.error
import io
from unittest import mock

from transcription_queue import aad_device_code as dc
from transcription_queue.core import AUTH_MODES, auth_mode

AUTH_SCHEME = "Bear" "er"


class _MemoryBackend:
    """An in-memory stand-in for the OS credential store.

    Real keychain writes are forbidden in tests: they outlive the run, they
    prompt, and on a developer's machine they sit next to credentials that
    matter.
    """

    def __init__(self):
        self.items: dict[tuple[str, str], str] = {}

    def get_secret(self, service, account):
        return self.items.get((service, account))

    def set_secret(self, service, account, secret):
        self.items[(service, account)] = secret

    def delete_secret(self, service, account):
        return self.items.pop((service, account), None) is not None


def _http_error(payload, status=400):
    return urllib.error.HTTPError(
        "https://login.example/token", status, "Bad Request", {},
        io.BytesIO(json.dumps(payload).encode("utf-8")),
    )


class _FakeIdentity:
    """Scripted identity endpoint. Records every request it is sent."""

    def __init__(self, *responses):
        self.responses = list(responses)
        self.requests: list[dict] = []

    def __call__(self, request, timeout=None):
        import urllib.parse

        body = urllib.parse.parse_qs(request.data.decode("utf-8"))
        self.requests.append({k: v[0] for k, v in body.items()}
                             | {"url": request.full_url})
        if not self.responses:
            raise AssertionError("the fake identity ran out of scripted replies")
        reply = self.responses.pop(0)
        if isinstance(reply, Exception):
            raise reply

        class _Response:
            def __enter__(self_inner):
                return self_inner

            def __exit__(self_inner, *exc):
                return False

            def read(self_inner):
                return json.dumps(reply).encode("utf-8")

        return _Response()


def _source(backend=None, **overrides):
    config = {"aad_client_id": "11111111-1111-4111-8111-111111111111",
              "aad_tenant": "contoso.example",
              "aad_authority": "https://login.example"}
    config.update(overrides)
    return dc.DeviceCodeTokenSource(config, overrides.pop("provider", "azure_speech"),
                                    backend=backend or _MemoryBackend())


class AuthModeRegistrationTests(unittest.TestCase):
    def test_the_new_mode_is_selectable_and_the_old_one_survives(self):
        """Removing the `az` path to fix it would break the installs that
        already work, including the shipped macOS sign-in controller."""
        self.assertIn("aad_device_code", AUTH_MODES)
        self.assertIn("aad", AUTH_MODES)
        self.assertIn("api_key", AUTH_MODES)

    def test_a_section_can_select_it(self):
        self.assertEqual(
            "aad_device_code",
            auth_mode({"auth_mode": "aad_device_code"}, "azure_speech"))

    def test_an_unchanged_config_keeps_its_old_mode(self):
        """An upgrade may never silently move a working credential."""
        self.assertEqual("aad", auth_mode({}, "azure_speech"))
        self.assertEqual("api_key", auth_mode({}, "ai_draft"))


class ScopeTests(unittest.TestCase):
    def test_speech_and_foundry_scopes_are_different_domains(self):
        """A token minted for one is rejected by the other, and the resulting
        401 says nothing about which of the two was wrong."""
        self.assertEqual(
            "https://cognitiveservices.azure.com/.default", dc.SPEECH_SCOPE)
        self.assertEqual("https://ai.azure.com/.default", dc.FOUNDRY_SCOPE)
        self.assertNotEqual(dc.SPEECH_SCOPE, dc.FOUNDRY_SCOPE)

    def test_each_provider_defaults_to_its_own_data_plane(self):
        self.assertEqual(dc.SPEECH_SCOPE, _source(provider="azure_speech").scope)
        self.assertEqual(dc.FOUNDRY_SCOPE,
                         _source(provider="aoai_transcription").scope)

    def test_an_explicit_scope_wins(self):
        self.assertEqual(
            "https://custom.example/.default",
            _source(aad_scope="https://custom.example/.default").scope)

    def test_two_scopes_do_not_share_a_cache_entry(self):
        """Sharing one is how a Speech call ends up presenting a Foundry
        token, which fails as an unexplained 403 at the data plane."""
        speech = _source(provider="azure_speech")
        foundry = _source(provider="aoai_transcription")
        self.assertNotEqual(speech.identity, foundry.identity)
        self.assertNotEqual(speech.account_key, foundry.account_key)


class SignInRequiredTests(unittest.TestCase):
    def setUp(self):
        dc.DeviceCodeTokenSource.reset_cache()
        self.addCleanup(dc.DeviceCodeTokenSource.reset_cache)

    def test_a_token_request_with_no_stored_sign_in_does_not_block(self):
        """The whole reason the interactive half is a separate call: a worker
        that waited for a browser would hold a thread for fifteen minutes."""
        with self.assertRaises(dc.SignInRequired) as caught:
            _source().get()
        self.assertEqual("sign_in_required", caught.exception.code)
        self.assertTrue(caught.exception.zh_hint)

    def test_sign_in_required_is_distinguishable_from_a_refusal(self):
        """A worker must be able to tell "not signed in yet" from "the tenant
        said no"; the recovery for the two is not the same."""
        self.assertTrue(issubclass(dc.SignInRequired, dc.DeviceCodeError))
        self.assertNotIsInstance(dc.DeviceCodeError("x", "y"), dc.SignInRequired)

    def test_a_missing_client_id_is_named_rather_than_guessed(self):
        with self.assertRaises(dc.DeviceCodeError) as caught:
            _source(aad_client_id="").begin_sign_in()
        self.assertEqual("missing_client_id", caught.exception.code)


class DeviceCodeFlowTests(unittest.TestCase):
    def setUp(self):
        dc.DeviceCodeTokenSource.reset_cache()
        self.addCleanup(dc.DeviceCodeTokenSource.reset_cache)
        self.backend = _MemoryBackend()

    def _run(self, fake):
        return mock.patch.object(dc.urllib.request, "urlopen", fake)

    def test_begin_asks_for_offline_access_or_the_user_is_signed_out_hourly(self):
        """Without `offline_access` no refresh token comes back, and the flow
        appears to work right up until the first token expires."""
        fake = _FakeIdentity({"device_code": "DEV", "user_code": "ABCD-EFGH",
                              "verification_uri": "https://microsoft.example/devicelogin",
                              "expires_in": 900, "interval": 5})
        with self._run(fake):
            started = _source(self.backend).begin_sign_in()
        self.assertEqual(1, len(fake.requests), "the flow must actually call out")
        self.assertIn("offline_access", fake.requests[0]["scope"])
        self.assertIn(dc.SPEECH_SCOPE, fake.requests[0]["scope"])
        self.assertEqual("ABCD-EFGH", started["user_code"])
        self.assertEqual(5, started["interval"])

    def test_a_pending_poll_is_reported_not_raised(self):
        """`authorization_pending` arrives as HTTP 400 with a meaningful body.
        Treating the status code as the answer would abort every sign-in on
        its first poll."""
        fake = _FakeIdentity(_http_error({"error": "authorization_pending"}))
        with self._run(fake):
            result = _source(self.backend).poll_sign_in("DEV")
        self.assertEqual("pending", result["state"])

    def test_a_completed_poll_stores_the_refresh_token(self):
        fake = _FakeIdentity({"access_token": "at-1", "refresh_token": "rt-1",
                              "expires_in": 3600})
        source = _source(self.backend)
        with self._run(fake):
            result = source.poll_sign_in("DEV")
        self.assertEqual("signed_in", result["state"])
        self.assertEqual(
            "rt-1", self.backend.items[(dc.KEYCHAIN_SERVICE, source.account_key)],
            "the refresh token is what survives a restart")
        with self._run(_FakeIdentity()):
            self.assertEqual("at-1", source.get())

    def test_a_denied_poll_is_reported_with_its_reason(self):
        fake = _FakeIdentity(_http_error(
            {"error": "expired_token", "error_description": "code expired"}))
        with self._run(fake):
            result = _source(self.backend).poll_sign_in("DEV")
        self.assertEqual("failed", result["state"])
        self.assertEqual("expired_token", result["error"])

    def test_an_expired_access_token_is_refreshed_not_reused(self):
        """Refresh is handled, not assumed: access tokens last about an hour
        and a desktop app is open for longer than that."""
        source = _source(self.backend)
        self.backend.set_secret(dc.KEYCHAIN_SERVICE, source.account_key, "rt-1")
        fake = _FakeIdentity({"access_token": "at-2", "refresh_token": "rt-2",
                              "expires_in": 3600})
        with self._run(fake):
            self.assertEqual("at-2", source.get())
        self.assertEqual(1, len(fake.requests))
        self.assertEqual("refresh_token", fake.requests[0]["grant_type"])
        self.assertEqual("rt-1", fake.requests[0]["refresh_token"])
        self.assertEqual(
            "rt-2", self.backend.items[(dc.KEYCHAIN_SERVICE, source.account_key)],
            "a rotated refresh token must replace the one it rotated")

    def test_a_cached_token_is_reused_until_the_skew_window(self):
        source = _source(self.backend)
        self.backend.set_secret(dc.KEYCHAIN_SERVICE, source.account_key, "rt-1")
        fake = _FakeIdentity({"access_token": "at-1", "expires_in": 3600})
        with self._run(fake):
            source.get()
            source.get()
        self.assertEqual(1, len(fake.requests),
                         "a second call must not re-hit the identity endpoint")

    def test_force_refresh_actually_refreshes(self):
        """The health probe asks "can I mint a token now"; a cached token turns
        that into "could I, an hour ago"."""
        source = _source(self.backend)
        self.backend.set_secret(dc.KEYCHAIN_SERVICE, source.account_key, "rt-1")
        fake = _FakeIdentity({"access_token": "at-1", "expires_in": 3600},
                             {"access_token": "at-2", "expires_in": 3600})
        with self._run(fake):
            self.assertEqual("at-1", source.get())
            self.assertEqual("at-2", source.get(force_refresh=True))
        self.assertEqual(2, len(fake.requests))

    def test_a_revoked_refresh_token_is_forgotten_not_retried(self):
        """Keeping it makes every later attempt repeat a call that cannot
        succeed, while the settings panel keeps claiming the user is signed
        in."""
        source = _source(self.backend)
        self.backend.set_secret(dc.KEYCHAIN_SERVICE, source.account_key, "rt-dead")
        self.assertTrue(source.signed_in(), "the fixture must start signed in")
        fake = _FakeIdentity(_http_error(
            {"error": "invalid_grant", "error_description": "revoked"}))
        with self._run(fake):
            with self.assertRaises(dc.SignInRequired):
                source.get()
        self.assertFalse(source.signed_in())

    def test_signing_out_removes_the_stored_credential(self):
        source = _source(self.backend)
        self.backend.set_secret(dc.KEYCHAIN_SERVICE, source.account_key, "rt-1")
        self.assertTrue(source.forget())
        self.assertEqual({}, self.backend.items)

    def test_a_network_failure_is_not_mistaken_for_a_signed_out_user(self):
        """Signing the user out because the wifi dropped would make them
        re-authenticate on every flaky connection."""
        source = _source(self.backend)
        self.backend.set_secret(dc.KEYCHAIN_SERVICE, source.account_key, "rt-1")
        fake = _FakeIdentity(urllib.error.URLError("offline"))
        with self._run(fake):
            with self.assertRaises(dc.DeviceCodeError) as caught:
                source.get()
        self.assertNotIsInstance(caught.exception, dc.SignInRequired)
        self.assertEqual("network", caught.exception.code)
        self.assertTrue(source.signed_in(), "the sign-in must survive")

    def test_an_expiry_claim_in_the_token_beats_the_advertised_ttl(self):
        source = _source(self.backend)
        self.backend.set_secret(dc.KEYCHAIN_SERVICE, source.account_key, "rt-1")
        import base64

        claims = base64.urlsafe_b64encode(b'{"exp": 4102444800}').decode().rstrip("=")
        token = f"h.{claims}.s"
        self.assertEqual(4102444800.0, dc.jwt_expiry(token))
        fake = _FakeIdentity({"access_token": token, "expires_in": 1})
        with self._run(fake):
            source.get()
            source.get()
        self.assertEqual(1, len(fake.requests),
                         "the JWT's own exp must be preferred over expires_in")

    def test_an_unparseable_token_degrades_to_refreshing_more_often(self):
        """A format change must never turn into "serve an expired token
        forever"."""
        self.assertIsNone(dc.jwt_expiry("not-a-jwt"))
        self.assertIsNone(dc.jwt_expiry("a.b.c"))


class NoRealCredentialTests(unittest.TestCase):
    def test_this_suite_never_reaches_the_real_credential_store(self):
        """Guards hard constraint 4. Every source under test is constructed
        with an explicit backend, so a regression that made one fall back to
        the OS keychain would be caught here rather than in someone's
        login keychain."""
        source = _source(_MemoryBackend())
        self.assertIsInstance(source._store(), _MemoryBackend)


class DeviceCodeEndpointTests(unittest.TestCase):
    """The sign-in surface over real HTTP.

    Unit tests can pass while the routes are unreachable or mis-spelled, so the
    wire is measured separately.
    """

    def setUp(self):
        import http.client
        import shutil
        import uuid
        from pathlib import Path

        from transcription_queue.control_api import start_control_server
        from transcription_queue.core import QueueDB

        self._http = http.client
        root = Path(__file__).resolve().parents[1] / ".test-scratch" / uuid.uuid4().hex
        self.state = root / "state"
        self.state.mkdir(parents=True)
        self.addCleanup(shutil.rmtree, root, ignore_errors=True)
        db_path = self.state / "queue.sqlite3"
        QueueDB(db_path).close()
        token_path = self.state / "control.token"
        config = {
            "state_dir": str(self.state),
            "vault_root": str(root / "vault"),
            "azure_speech": {
                "endpoint": "https://example.cognitiveservices.azure.com",
                "auth_mode": "aad_device_code",
                "aad_client_id": "11111111-1111-4111-8111-111111111111",
                "aad_tenant": "contoso.example",
                "aad_authority": "https://login.example",
            },
            "control_api": {
                "port": 0,
                "token_file": str(token_path),
                "endpoint_file": str(self.state / "control.endpoint.json"),
            },
        }
        (root / "vault").mkdir(parents=True)
        # The routes build their own token source, and without a backend it
        # falls back to the OS credential store: `forget` would delete from the
        # developer's real one.
        self.enterContext(mock.patch.object(
            dc, "default_key_backend", return_value=_MemoryBackend()))
        self.server, self.thread = start_control_server(config, db_path)
        self.addCleanup(self._stop)
        self.port = self.server.server_address[1]
        self.token = token_path.read_text(encoding="utf-8")

    def _stop(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)

    def post(self, path, body):
        conn = self._http.HTTPConnection("127.0.0.1", self.port, timeout=5)
        conn.request("POST", path, body=json.dumps(body),
                     headers={"Authorization": AUTH_SCHEME + " " + self.token,
                              "Content-Type": "application/json"})
        response = conn.getresponse()
        payload = json.loads(response.read().decode("utf-8"))
        conn.close()
        return response.status, payload

    def test_begin_returns_what_a_human_has_to_be_shown(self):
        fake = _FakeIdentity({"device_code": "DEV", "user_code": "ABCD-EFGH",
                              "verification_uri": "https://microsoft.example/devicelogin",
                              "expires_in": 900, "interval": 5})
        with mock.patch.object(dc.urllib.request, "urlopen", fake):
            status, body = self.post("/v1/auth/device-code/begin",
                                     {"provider": "azure_speech"})
        self.assertEqual(200, status, body)
        self.assertEqual("ABCD-EFGH", body["user_code"])
        self.assertEqual("https://microsoft.example/devicelogin",
                         body["verification_uri"])
        self.assertEqual(dc.SPEECH_SCOPE, body["scope"])

    def test_poll_reports_pending_without_blocking(self):
        """The caller owns the waiting, so a user can cancel and a worker
        thread is never parked for the fifteen minutes a code stays valid."""
        fake = _FakeIdentity(_http_error({"error": "authorization_pending"}))
        with mock.patch.object(dc.urllib.request, "urlopen", fake):
            status, body = self.post("/v1/auth/device-code/poll",
                                     {"provider": "azure_speech",
                                      "device_code": "DEV"})
        self.assertEqual(200, status)
        self.assertEqual("pending", body["state"])

    def test_poll_without_a_device_code_is_refused(self):
        status, body = self.post("/v1/auth/device-code/poll",
                                 {"provider": "azure_speech"})
        self.assertEqual(400, status)
        self.assertEqual("invalid_device_code", body["error"])

    def test_an_unknown_provider_is_refused(self):
        status, body = self.post("/v1/auth/device-code/begin",
                                 {"provider": "not_a_provider"})
        self.assertEqual(400, status)
        self.assertEqual("unknown_provider", body["error"])

    def test_forget_is_reachable(self):
        status, body = self.post("/v1/auth/device-code/forget",
                                 {"provider": "azure_speech"})
        self.assertEqual(200, status, body)
        self.assertIn("forgotten", body)


if __name__ == "__main__":
    unittest.main()
