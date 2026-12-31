"""Tests for graph_client.py over the SDK FakeHttp (services.http.request)."""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from eva_teams_pipeline_plugin.graph_auth import GraphCredentials, MicrosoftGraphTokenProvider
from eva_teams_pipeline_plugin.graph_client import (
    MicrosoftGraphAPIError,
    MicrosoftGraphClient,
    MicrosoftGraphClientError,
)
from fakes import GraphHttp, json_response, raw_response


def _client(routes=(), *, sleep=None, max_retries: int = 3, token: str = "graph-token"):
    http = GraphHttp(routes, token=token)
    provider = MicrosoftGraphTokenProvider(GraphCredentials("tenant", "client", "secret"), http=http)
    client = MicrosoftGraphClient(provider, http=http, sleep=sleep, max_retries=max_retries)
    return client, http


def _graph_auths(http: GraphHttp) -> list[str | None]:
    return [request["headers"].get("Authorization") for request in http.graph_requests()]


def test_attaches_bearer_token_header():
    client, http = _client([("GET", "/v1.0/me", json_response({"ok": True}))])
    payload = asyncio.run(client.get_json("/me"))
    assert payload == {"ok": True}
    assert _graph_auths(http) == ["Bearer graph-token"]
    assert http.graph_requests()[0]["url"] == "https://graph.microsoft.com/v1.0/me"


def test_query_params_are_encoded_into_the_url():
    client, http = _client([("GET", "/users/org-1/onlineMeetings", json_response({"value": []}))])
    asyncio.run(client.get_json("/users/org-1/onlineMeetings",
                                params={"$filter": "JoinWebUrl eq 'https://teams.microsoft.com/meet/code'"}))
    url = http.graph_requests()[0]["url"]
    assert url.startswith("https://graph.microsoft.com/v1.0/users/org-1/onlineMeetings?$filter=")
    assert "JoinWebUrl%20eq%20" in url


def test_retries_on_rate_limit_and_uses_retry_after():
    calls: list[int] = []
    sleeps: list[float] = []

    def handler(request):
        calls.append(1)
        if len(calls) == 1:
            return json_response({"error": {"code": "TooManyRequests", "message": "slow down"}},
                                 status=429, headers={"Retry-After": "3"})
        return json_response({"ok": True})

    async def fake_sleep(delay: float) -> None:
        sleeps.append(delay)

    client, _http = _client([("GET", "/v1.0/me", handler)], sleep=fake_sleep, max_retries=2)
    payload = asyncio.run(client.get_json("/me"))

    assert payload == {"ok": True}
    assert len(calls) == 2
    assert sleeps == [3.0]


def test_unauthorized_graph_request_refreshes_the_token_once():
    calls: list[int] = []

    def handler(request):
        calls.append(1)
        if len(calls) == 1:
            return json_response({"error": {"code": "InvalidAuthenticationToken", "message": "expired"}}, status=401)
        return json_response({"ok": True})

    client, http = _client([("GET", "/v1.0/me", handler)], max_retries=2)
    payload = asyncio.run(client.get_json("/me"))

    assert payload == {"ok": True}
    assert len(calls) == 2
    assert http.token_calls == 2


def test_download_accepts_stream_content_by_default(tmp_path: Path):
    client, http = _client([
        ("GET", "recording-1/content", raw_response(b"recording-bytes", headers={"content-type": "video/mp4"})),
    ])
    destination = tmp_path / "recording.mp4"

    result = asyncio.run(client.download_to_file("/recordings/recording-1/content", destination))

    assert destination.read_bytes() == b"recording-bytes"
    assert result["content_type"] == "video/mp4"
    assert result["size_bytes"] == len(b"recording-bytes")
    assert http.graph_requests()[0]["headers"]["Accept"] == "*/*"


def test_invalid_json_response_raises_client_error():
    client, _http = _client([
        ("GET", "/v1.0/me", raw_response(b"not-json", headers={"content-type": "application/json"})),
    ])
    with pytest.raises(MicrosoftGraphClientError):
        asyncio.run(client.get_json("/me"))


def test_external_download_url_omits_authorization_and_skips_401_token_refresh(tmp_path: Path):
    seen: list[tuple[str, str | None]] = []

    def handler(request):
        seen.append((request["url"], request["headers"].get("Authorization")))
        if "unauthorized" in request["url"]:
            return raw_response(b"expired preauth", status=401)
        return raw_response(b"external-bytes", headers={"content-type": "video/mp4"})

    client, http = _client(
        [("GET", "sharepoint.com", handler), ("GET", "blob.core.windows.net", handler)], max_retries=2)
    target = tmp_path / "ext.mp4"
    result = asyncio.run(client.download_to_file(
        "https://tenant.sharepoint.com/sites/eng/recording.mp4?tempauth=abc", target))

    assert target.read_bytes() == b"external-bytes"
    assert result["size_bytes"] == len(b"external-bytes")
    assert http.token_calls == 0
    assert seen == [("https://tenant.sharepoint.com/sites/eng/recording.mp4?tempauth=abc", None)]

    # 401 from an off-origin URL must not fetch a token or retry.
    seen.clear()
    bad_target = tmp_path / "unauth.mp4"
    with pytest.raises(MicrosoftGraphAPIError) as exc_info:
        asyncio.run(client.download_to_file("https://blob.core.windows.net/unauthorized.mp4", bad_target))
    assert exc_info.value.status_code == 401
    assert len(seen) == 1
    assert http.token_calls == 0
    assert not bad_target.exists()


def test_authorization_requires_exact_graph_scheme_host_and_port():
    client, http = _client([("GET", "", json_response({"ok": True}))])
    urls = [
        "https://graph.microsoft.com:443/v1.0/me",
        "http://graph.microsoft.com/v1.0/me",
        "https://graph.microsoft.com:8443/v1.0/me",
        "https://graph.microsoft.com.evil.example/v1.0/me",
    ]
    for target_url in urls:
        asyncio.run(client.get_json(target_url))

    assert _graph_auths(http) == ["Bearer graph-token", None, None, None]


def test_download_redirect_keeps_auth_on_same_origin_and_never_reattaches_after_off_origin(tmp_path: Path):
    seen: list[tuple[str, str | None]] = []

    def handler(request):
        url = request["url"]
        seen.append((url, request["headers"].get("Authorization")))
        if url.endswith("/v1.0/recordings/r1/content"):
            return raw_response(status=302, headers={"Location": "/v1.0/recordings/r1/stream"})
        if url.endswith("/v1.0/recordings/r1/stream"):
            return raw_response(status=307, headers={"Location": "https://cdn.example/hop"})
        if "cdn.example" in url:
            return raw_response(status=302, headers={"Location": "https://graph.microsoft.com/v1.0/final"})
        return raw_response(b"final-bytes")

    client, _http = _client([
        ("GET", "/v1.0/recordings/r1/content", handler),
        ("GET", "/v1.0/recordings/r1/stream", handler),
        ("GET", "cdn.example/hop", handler),
        ("GET", "graph.microsoft.com/v1.0/final", handler),
    ])
    destination = tmp_path / "chained.mp4"
    asyncio.run(client.download_to_file("/recordings/r1/content", destination))

    assert destination.read_bytes() == b"final-bytes"
    assert seen == [
        ("https://graph.microsoft.com/v1.0/recordings/r1/content", "Bearer graph-token"),
        ("https://graph.microsoft.com/v1.0/recordings/r1/stream", "Bearer graph-token"),
        ("https://cdn.example/hop", None),
        ("https://graph.microsoft.com/v1.0/final", None),
    ]


def test_download_fails_closed_on_bad_redirects_and_non_2xx_without_writing_file(tmp_path: Path):
    # 1. 302 with missing Location header.
    client, _http = _client([("GET", "/recordings/r1/content", raw_response(b"<html>no location</html>", status=302))])
    target = tmp_path / "missing-loc.mp4"
    with pytest.raises(MicrosoftGraphAPIError) as exc_info:
        asyncio.run(client.download_to_file("/recordings/r1/content", target))
    assert exc_info.value.status_code == 302
    assert not target.exists()

    # 2. Non-redirect 3xx (304 Not Modified).
    client_304, _http = _client([("GET", "/recordings/r1/content", raw_response(status=304))])
    target_304 = tmp_path / "not-modified.mp4"
    with pytest.raises(MicrosoftGraphAPIError) as exc_info:
        asyncio.run(client_304.download_to_file("/recordings/r1/content", target_304))
    assert exc_info.value.status_code == 304
    assert not target_304.exists()

    # 3. Excessive redirect hops (> 5).
    hops: list[str] = []

    def infinite_redirect(request):
        hops.append(request["url"])
        if "content" in request["url"]:
            return raw_response(status=302, headers={"Location": "https://cdn.example/hop-1"})
        return raw_response(status=302, headers={"Location": f"https://cdn.example/hop-{len(hops)}"})

    client_loop, _http = _client([("GET", "", infinite_redirect)])
    target_loop = tmp_path / "loop.mp4"
    with pytest.raises(MicrosoftGraphClientError, match="exceeded 5 redirects"):
        asyncio.run(client_loop.download_to_file("/recordings/r1/content", target_loop))
    assert len(hops) == 6
    assert not target_loop.exists()

    # 4. HTTPS -> HTTP downgrade redirect is refused.
    client_http, _http = _client([
        ("GET", "/recordings/r1/content", raw_response(status=302, headers={"Location": "http://insecure.example/rec.mp4"})),
    ])
    target_http = tmp_path / "downgrade.mp4"
    with pytest.raises(MicrosoftGraphClientError, match="disallowed redirect"):
        asyncio.run(client_http.download_to_file("/recordings/r1/content", target_http))
    assert not target_http.exists()
