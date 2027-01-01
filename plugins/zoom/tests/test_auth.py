"""Offline tests for Zoom Server-to-Server OAuth credentials and token caching."""

from __future__ import annotations

import base64

import pytest
from conftest import (
    ACCOUNT_ID_ENV,
    CLIENT_ID_ENV,
    CLIENT_SECRET_ENV,
    CREDS,
    TOKEN,
    FakeHttp,
    json_response,
    token_route,
)

from hermes_sdk import HttpError
from hermes_sdk.testing import FakeServices

ENV_NAMES = (ACCOUNT_ID_ENV, CLIENT_ID_ENV, CLIENT_SECRET_ENV)


def _credentials(auth, secrets):
    services = FakeServices(secrets=secrets).to_services()
    return auth.ZoomCredentials.from_services(services)


def _provider(auth, http, *, clock=None, skew_seconds=120, secrets=None):
    credentials = _credentials(auth, CREDS if secrets is None else secrets)
    return auth.ZoomTokenProvider(
        credentials,
        http=http,
        clock=clock or (lambda: 1000.0),
        skew_seconds=skew_seconds,
    )


def test_credentials_from_services_reads_declared_secrets(submodule):
    auth = submodule("auth")
    creds = _credentials(auth, CREDS)
    assert creds.account_id == CREDS[ACCOUNT_ID_ENV]
    assert creds.client_id == CREDS[CLIENT_ID_ENV]
    assert creds.client_secret == CREDS[CLIENT_SECRET_ENV]
    assert auth.missing_env(FakeServices(secrets=CREDS).to_services()) == []


def test_missing_credentials_names_all_env_vars(submodule):
    auth = submodule("auth")
    with pytest.raises(auth.ZoomError) as excinfo:
        _credentials(auth, {})
    error = excinfo.value
    assert error.reason == "not_configured"
    message = str(error)
    for name in ENV_NAMES:
        assert name in message
    assert "marketplace.zoom.us" in message
    assert "Server-to-Server OAuth" in message
    services = FakeServices(secrets={}).to_services()
    assert auth.missing_env(services) == list(ENV_NAMES)


def test_partial_credentials_report_the_missing_names(submodule):
    auth = submodule("auth")
    secrets = {ACCOUNT_ID_ENV: "acct-only", CLIENT_SECRET_ENV: "   "}
    services = FakeServices(secrets=secrets).to_services()
    assert auth.missing_env(services) == [CLIENT_ID_ENV, CLIENT_SECRET_ENV]
    with pytest.raises(auth.ZoomError) as excinfo:
        auth.ZoomCredentials.from_services(services)
    message = str(excinfo.value)
    assert CLIENT_ID_ENV in message and CLIENT_SECRET_ENV in message
    assert excinfo.value.reason == "not_configured"


def test_token_provider_fetches_and_caches(submodule):
    auth = submodule("auth")
    http = FakeHttp([token_route()])
    provider = _provider(auth, http)
    token = provider.get_access_token()
    assert token == TOKEN
    assert http.count("zoom.us/oauth/token", "POST") == 1
    request = http.requests[0]
    assert request["url"].startswith("https://zoom.us/oauth/token?")
    assert request["params"]["grant_type"] == "account_credentials"
    assert request["params"]["account_id"] == CREDS[ACCOUNT_ID_ENV]
    basic = request["headers"]["authorization"]
    assert basic.startswith("Basic ")
    decoded = base64.b64decode(basic.split(" ", 1)[1]).decode("utf-8")
    assert decoded == f"{CREDS[CLIENT_ID_ENV]}:{CREDS[CLIENT_SECRET_ENV]}"
    assert request["headers"]["content-type"] == "application/x-www-form-urlencoded"

    # Second call reuses the cached token.
    assert provider.get_access_token() == TOKEN
    assert http.count("zoom.us/oauth/token", "POST") == 1
    status = provider.cached_status()
    assert status["configured"] is True
    assert status["token_cached"] is True
    assert 3500 <= status["expires_in_seconds"] <= 3599
    assert status["scope"].startswith("meeting:read:admin")
    assert TOKEN not in str(status)
    assert CREDS[CLIENT_SECRET_ENV] not in str(status)


def test_token_provider_refreshes_shortly_before_expiry(submodule):
    auth = submodule("auth")
    now = [1000.0]
    http = FakeHttp([token_route()])
    provider = _provider(auth, http, clock=lambda: now[0])
    provider.get_access_token()
    assert http.count("zoom.us/oauth/token", "POST") == 1
    # expires_in 3599, skew = min(120, 359) = 120 -> refresh_at = 1000 + 3479
    now[0] = 1000.0 + 3400.0
    provider.get_access_token()
    assert http.count("zoom.us/oauth/token", "POST") == 1
    now[0] = 1000.0 + 3480.0
    provider.get_access_token()
    assert http.count("zoom.us/oauth/token", "POST") == 2
    assert provider.cached_status()["expires_in_seconds"] == 3599


def test_short_lived_token_uses_a_fractional_skew(submodule):
    auth = submodule("auth")
    now = [500.0]
    payload = {"access_token": "short-lived-token", "token_type": "bearer", "expires_in": 30, "scope": "meeting:read"}
    http = FakeHttp([("POST", "zoom.us/oauth/token", json_response(payload))])
    provider = _provider(auth, http, clock=lambda: now[0])
    assert provider.get_access_token() == "short-lived-token"
    now[0] = 500.0 + 26.0  # skew = min(120, 3) = 3 -> refresh at 527
    provider.get_access_token()
    assert http.count("zoom.us/oauth/token", "POST") == 1
    now[0] = 528.0
    provider.get_access_token()
    assert http.count("zoom.us/oauth/token", "POST") == 2


def test_force_refresh_and_invalidate_fetch_again(submodule):
    auth = submodule("auth")
    http = FakeHttp([token_route()])
    provider = _provider(auth, http)
    provider.get_access_token()
    provider.get_access_token(force_refresh=True)
    assert http.count("zoom.us/oauth/token", "POST") == 2
    provider.invalidate()
    assert provider.cached_status()["token_cached"] is False
    provider.get_access_token()
    assert http.count("zoom.us/oauth/token", "POST") == 3


def test_invalid_client_is_reported_as_auth_failed_without_leaking_secrets(submodule):
    auth = submodule("auth")
    from conftest import fixture_json

    http = FakeHttp(
        [("POST", "zoom.us/oauth/token", json_response(fixture_json("oauth_error_invalid_client.json"), status=401))]
    )
    provider = _provider(auth, http)
    with pytest.raises(auth.ZoomError) as excinfo:
        provider.get_access_token()
    error = excinfo.value
    assert error.reason == "auth_failed"
    assert error.status == 401
    assert "Invalid client_id or client_secret" in str(error)
    assert CLIENT_SECRET_ENV in str(error)
    for secret in (CREDS[CLIENT_SECRET_ENV], CREDS[CLIENT_ID_ENV]):
        assert secret not in str(error)


def test_token_endpoint_non_json_and_missing_fields_are_invalid_responses(submodule):
    auth = submodule("auth")
    http = FakeHttp([("POST", "zoom.us/oauth/token", json_response({"token_type": "bearer"}, status=200))])
    with pytest.raises(auth.ZoomError) as excinfo:
        _provider(auth, http).get_access_token()
    assert excinfo.value.reason == "invalid_response"
    assert "access_token" in str(excinfo.value)

    http = FakeHttp(
        [("POST", "zoom.us/oauth/token", json_response({"access_token": "x", "expires_in": "soon"}))]
    )
    with pytest.raises(auth.ZoomError) as excinfo:
        _provider(auth, http).get_access_token()
    assert excinfo.value.reason == "invalid_response"
    assert "expires_in" in str(excinfo.value)

    http = FakeHttp(
        [("POST", "zoom.us/oauth/token", json_response({"access_token": "x", "expires_in": 0}))]
    )
    with pytest.raises(auth.ZoomError) as excinfo:
        _provider(auth, http).get_access_token()
    assert excinfo.value.reason == "invalid_response"

    from hermes_sdk import HttpResponse

    http = FakeHttp([("POST", "zoom.us/oauth/token", HttpResponse(200, {"Content-Type": "text/plain"}, b"not json"))])
    with pytest.raises(auth.ZoomError) as excinfo:
        _provider(auth, http).get_access_token()
    assert excinfo.value.reason == "invalid_response"


def test_token_endpoint_server_error_and_policy_refusal(submodule):
    auth = submodule("auth")
    from hermes_sdk import HttpResponse

    http = FakeHttp(
        [("POST", "zoom.us/oauth/token", HttpResponse(503, {"Content-Type": "text/html"}, b"<html>unavailable</html>"))]
    )
    with pytest.raises(auth.ZoomError) as excinfo:
        _provider(auth, http).get_access_token()
    assert excinfo.value.reason == "api_error"
    assert excinfo.value.status == 503
    assert "503" in str(excinfo.value)

    refusing = FakeHttp([("POST", "zoom.us/oauth/token", HttpError("blocked by policy", "refused"))])
    with pytest.raises(auth.ZoomError) as excinfo:
        _provider(auth, refusing).get_access_token()
    assert excinfo.value.reason == "policy_refused"

    failing = FakeHttp([("POST", "zoom.us/oauth/token", HttpError("connection reset", "failed"))])
    with pytest.raises(auth.ZoomError) as excinfo:
        _provider(auth, failing).get_access_token()
    assert excinfo.value.reason == "network_error"


def test_credentials_digest_hides_secret_material(submodule):
    auth = submodule("auth")
    one = _credentials(auth, CREDS)
    two = auth.ZoomCredentials(one.account_id, one.client_id, "different-secret")
    digest_one = auth.credentials_digest(one)
    assert digest_one != auth.credentials_digest(two)
    assert CREDS[CLIENT_SECRET_ENV] not in digest_one
