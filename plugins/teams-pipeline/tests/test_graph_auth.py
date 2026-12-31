"""Tests for graph_auth.py over the SDK FakeServices (secrets + services.http)."""

from __future__ import annotations

import asyncio

import pytest

from hermes_sdk.testing import FakeServices, TestHost

from eva_teams_pipeline_plugin.graph_auth import (
    CachedAccessToken,
    DEFAULT_GRAPH_SCOPE,
    GraphCredentials,
    MicrosoftGraphConfigError,
    MicrosoftGraphTokenError,
    MicrosoftGraphTokenProvider,
)
from fakes import GRAPH_SECRETS, GraphHttp


def test_from_env_raises_for_missing_required_values():
    with pytest.raises(MicrosoftGraphConfigError) as exc:
        GraphCredentials.from_env({})
    assert "MSGRAPH_TENANT_ID" in str(exc.value)
    assert "MSGRAPH_CLIENT_ID" in str(exc.value)
    assert "MSGRAPH_CLIENT_SECRET" in str(exc.value)


def test_from_env_optional_returns_none_when_not_configured():
    assert GraphCredentials.from_env({}, required=False) is None


def test_from_env_builds_normalized_credentials():
    creds = GraphCredentials.from_env(
        {
            "MSGRAPH_TENANT_ID": "tenant-123",
            "MSGRAPH_CLIENT_ID": "client-456",
            "MSGRAPH_CLIENT_SECRET": "secret-789",
        }
    )
    assert creds is not None
    assert creds.scope == DEFAULT_GRAPH_SCOPE
    assert creds.token_url.endswith("/tenant-123/oauth2/v2.0/token")


def test_from_secrets_reads_the_declared_profile_secrets(tmp_path, plugin):
    """The serving profile's declared MSGRAPH_* secrets, not the process environment."""
    http = GraphHttp()
    services = FakeServices(
        secrets={**GRAPH_SECRETS, "MSGRAPH_SCOPE": "https://graph.microsoft.com/Custom.Scope",
                 "MSGRAPH_AUTHORITY_URL": "https://login.example.test"},
        http=http)
    with TestHost(plugin.plugin, services=services, plugin_id="teams-pipeline"):
        bound = services.to_services()
        creds = GraphCredentials.from_secrets(bound)
        assert (creds.tenant_id, creds.client_id, creds.client_secret) == ("tenant", "client", "secret")
        assert creds.scope == "https://graph.microsoft.com/Custom.Scope"
        assert creds.token_url == "https://login.example.test/tenant/oauth2/v2.0/token"
        assert GraphCredentials.from_env({}, required=False) is None


def test_reuses_cached_token_until_expiry():
    http = GraphHttp(token="token-1")
    http.token_payload = None
    provider = MicrosoftGraphTokenProvider(GraphCredentials("tenant", "client", "secret"), http=http)

    async def main():
        return await provider.get_access_token(), await provider.get_access_token()

    first, second = asyncio.run(main())

    assert first == "token-1"
    assert second == "token-1"
    assert http.token_calls == 1
    token_request = http.requests[0]
    assert token_request["method"] == "POST"
    assert token_request["url"] == "https://login.microsoftonline.com/tenant/oauth2/v2.0/token"
    assert b"grant_type=client_credentials" in token_request["content"]
    assert b"client_secret=secret" in token_request["content"]


def test_concurrent_calls_share_one_token_fetch():
    http = GraphHttp()
    provider = MicrosoftGraphTokenProvider(GraphCredentials("tenant", "client", "secret"), http=http)
    calls: list[int] = []

    async def _fake_fetch():
        calls.append(1)
        await asyncio.sleep(0)
        return CachedAccessToken(access_token="token-1", token_type="Bearer", expires_at=9_999_999_999)

    provider._fetch_access_token = _fake_fetch  # type: ignore[method-assign]

    async def main():
        return await asyncio.gather(provider.get_access_token(), provider.get_access_token())

    first, second = asyncio.run(main())

    assert first == "token-1"
    assert second == "token-1"
    assert len(calls) == 1


def test_http_error_includes_server_message():
    http = GraphHttp(token_status=401, token_payload={"error": "invalid_client", "error_description": "bad secret"})
    provider = MicrosoftGraphTokenProvider(GraphCredentials("tenant", "client", "secret"), http=http)

    with pytest.raises(MicrosoftGraphTokenError) as exc:
        asyncio.run(provider.get_access_token())
    assert "bad secret" in str(exc.value)


def test_inspect_token_health_reports_configuration():
    provider = MicrosoftGraphTokenProvider(GraphCredentials("tenant", "client", "secret"), http=GraphHttp())
    health = provider.inspect_token_health()
    assert health["configured"] is True
    assert health["tenant_id"] == "tenant"
    assert health["cached"] is False
    assert health["token_url"].endswith("/tenant/oauth2/v2.0/token")


def test_transport_error_maps_to_token_error():
    from hermes_sdk import HttpError

    class FailingHttp:
        def request(self, method, url, **kwargs):
            raise HttpError("Eva policy refuses this destination", "refused")

    provider = MicrosoftGraphTokenProvider(GraphCredentials("tenant", "client", "secret"), http=FailingHttp())
    with pytest.raises(MicrosoftGraphTokenError, match="refuses"):
        asyncio.run(provider.get_access_token())
