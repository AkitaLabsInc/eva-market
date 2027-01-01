"""Offline tests for the Zoom REST client: auth headers, retries, policy, redirects."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from email.utils import format_datetime

import pytest
from conftest import (
    TOKEN,
    FakeHttp,
    empty_response,
    fixture_json,
    json_response,
    redirect_response,
    text_response,
    token_route,
)

from hermes_sdk import HttpError
from hermes_sdk.testing import FakePolicy


def _client(
    submodule,
    routes=(),
    *,
    policy=None,
    max_retries: int = 2,
    token_responses=None,
    base_url: str = "https://api.zoom.us/v2",
):
    auth = submodule("auth")
    client_mod = submodule("client")
    token_route_spec = ("POST", "https://zoom.us/oauth/token", token_responses if token_responses is not None else json_response(fixture_json("oauth_token.json")))
    http = FakeHttp([token_route_spec, *routes])
    credentials = auth.ZoomCredentials("acct-x", "client-x", "secret-x")
    provider = auth.ZoomTokenProvider(credentials, http=http, clock=lambda: 1000.0)
    sleeps: list[float] = []
    client = client_mod.ZoomClient(
        provider,
        http=http,
        policy=policy,
        base_url=base_url,
        max_retries=max_retries,
        sleep=sleeps.append,
    )
    return client, http, sleeps


def _sequence(responses):
    queue = list(responses)

    def responder(_record):
        if not queue:
            raise AssertionError("no queued response left")
        item = queue.pop(0)
        if isinstance(item, BaseException):
            raise item
        return item

    return responder


def test_request_json_adds_bearer_token_and_encodes_params(submodule):
    client, http, _ = _client(
        submodule,
        [("GET", "/users/me/meetings", json_response({"meetings": [], "total_records": 0}))],
    )
    payload = client.request_json(
        "GET",
        "/users/me/meetings",
        params={"type": "upcoming", "page_size": 5, "next_page_token": None, "empty": ""},
    )
    assert payload == {"meetings": [], "total_records": 0}
    assert http.count("zoom.us/oauth/token", "POST") == 1
    api = [record for record in http.requests if record["path"] == "/v2/users/me/meetings"][0]
    assert api["headers"]["authorization"] == f"Bearer {TOKEN}"
    assert api["headers"]["user-agent"] == "Eva-Zoom-Plugin/0.1.0"
    assert api["headers"]["accept"] == "application/json"
    assert api["params"] == {"type": "upcoming", "page_size": "5"}
    assert "content-type" not in api["headers"]


def test_no_content_response_returns_none(submodule):
    client, http, _ = _client(submodule, [("DELETE", "/meetings/123", empty_response(204))])
    assert client.request_json("DELETE", "/meetings/123") is None


def test_post_meeting_sends_json_body_and_content_type(submodule):
    client, http, _ = _client(
        submodule,
        [("POST", "/users/me/meetings", json_response(fixture_json("meeting_create_response.json"), status=201))],
    )
    payload = client.request_json(
        "POST", "/users/me/meetings", json_body={"topic": "Hello", "type": 2}
    )
    assert payload["id"] == 93123456789
    api = [record for record in http.requests if record["path"] == "/v2/users/me/meetings"][0]
    assert api["json"] == {"topic": "Hello", "type": 2}
    assert api["headers"]["content-type"] == "application/json"


def test_401_refreshes_token_once_and_retries(submodule):
    tokens = _sequence(
        [
            json_response({"access_token": "token-one", "expires_in": 3599}),
            json_response({"access_token": "token-two", "expires_in": 3599}),
        ]
    )
    api = _sequence(
        [
            json_response(fixture_json("error_401.json"), status=401),
            json_response({"meetings": [{"id": 1}], "total_records": 1}),
        ]
    )
    client, http, sleeps = _client(
        submodule,
        [("GET", "/users/me/meetings", api)],
        token_responses=tokens,
    )
    payload = client.request_json("GET", "/users/me/meetings")
    assert payload["meetings"] == [{"id": 1}]
    assert sleeps == []
    assert http.count("zoom.us/oauth/token", "POST") == 2
    auth_headers = [
        record["headers"]["authorization"]
        for record in http.requests
        if record["path"] == "/v2/users/me/meetings"
    ]
    assert auth_headers == ["Bearer token-one", "Bearer token-two"]


def test_second_401_is_auth_failed(submodule):
    client, http, _ = _client(
        submodule,
        [("GET", "/users/me/meetings", json_response(fixture_json("error_401.json"), status=401))],
    )
    with pytest.raises(submodule("errors").ZoomError) as excinfo:
        client.request_json("GET", "/users/me/meetings")
    error = excinfo.value
    assert error.reason == "auth_failed" and error.status == 401
    assert "Invalid access token" in str(error)
    assert "scopes" in str(error)
    assert http.count("/v2/users/me/meetings", "GET") == 2
    assert http.count("zoom.us/oauth/token", "POST") == 2
    assert TOKEN not in str(error)


def test_429_retries_honouring_retry_after_then_succeeds(submodule):
    api = _sequence(
        [
            json_response(fixture_json("error_429.json"), status=429, headers={"Retry-After": "1"}),
            json_response({"meetings": [], "total_records": 0}),
        ]
    )
    client, http, sleeps = _client(submodule, [("GET", "/users/me/meetings", api)])
    payload = client.request_json("GET", "/users/me/meetings")
    assert payload["total_records"] == 0
    assert sleeps == [1.0]
    assert http.count("/v2/users/me/meetings", "GET") == 2


def test_429_exhausted_raises_rate_limited(submodule):
    client, http, sleeps = _client(
        submodule,
        [("GET", "/users/me/meetings", json_response(fixture_json("error_429.json"), status=429, headers={"Retry-After": "5"}))],
        max_retries=1,
    )
    with pytest.raises(submodule("errors").ZoomError) as excinfo:
        client.request_json("GET", "/users/me/meetings")
    error = excinfo.value
    assert error.reason == "rate_limited" and error.status == 429
    assert error.retry_after_seconds == 5.0
    assert "Retry after 5s" in str(error)
    assert sleeps == [5.0]
    assert http.count("/v2/users/me/meetings", "GET") == 2


def test_retry_after_is_capped_at_eight_seconds(submodule):
    api = _sequence(
        [
            json_response({"code": 429, "message": "slow down"}, status=429, headers={"Retry-After": "120"}),
            json_response({"ok": True}),
        ]
    )
    client, _, sleeps = _client(submodule, [("GET", "/x", api)])
    assert client.request_json("GET", "/x") == {"ok": True}
    assert sleeps == [8.0]


def test_5xx_retries_with_exponential_backoff(submodule):
    api = _sequence(
        [
            json_response({"message": "temporary"}, status=500),
            json_response({"message": "still temporary"}, status=502),
            json_response({"ok": True}),
        ]
    )
    client, http, sleeps = _client(submodule, [("GET", "/x", api)], max_retries=2)
    assert client.request_json("GET", "/x") == {"ok": True}
    assert sleeps == [0.5, 1.0]
    assert http.count("/v2/x", "GET") == 3


def test_5xx_exhausted_maps_to_api_error(submodule):
    client, http, sleeps = _client(
        submodule,
        [("GET", "/x", json_response({"message": "down"}, status=503))],
        max_retries=1,
    )
    with pytest.raises(submodule("errors").ZoomError) as excinfo:
        client.request_json("GET", "/x")
    assert excinfo.value.reason == "api_error" and excinfo.value.status == 503
    assert "Zoom server error (HTTP 503): down" in str(excinfo.value)
    assert sleeps == [0.5]


@pytest.mark.parametrize(
    "status, fixture, reason, needle",
    [
        (400, "error_400.json", "bad_request", "Invalid parameter: start_time"),
        (403, None, "forbidden", "Forbidden"),
        (404, "error_404.json", "not_found", "Meeting does not exist"),
    ],
)
def test_client_errors_do_not_retry_and_preserve_zoom_detail(
    submodule, status, fixture, reason, needle
):
    if fixture is None:
        body = json_response({"code": 200, "message": "Forbidden"}, status=status)
    else:
        body = json_response(fixture_json(fixture), status=status)
    client, http, sleeps = _client(submodule, [("GET", "/x", body)])
    with pytest.raises(submodule("errors").ZoomError) as excinfo:
        client.request_json("GET", "/x")
    error = excinfo.value
    assert error.reason == reason and error.status == status
    assert needle in str(error)
    if fixture is not None:
        assert "(code " in str(error)
    assert sleeps == []
    assert http.count("/v2/x", "GET") == 1


def test_transport_errors_retry_then_succeed_or_fail(submodule):
    api = _sequence(
        [
            HttpError("peer reset", "failed"),
            json_response({"ok": True}),
        ]
    )
    client, http, sleeps = _client(submodule, [("GET", "/x", api)])
    assert client.request_json("GET", "/x") == {"ok": True}
    assert sleeps == [0.5]
    assert http.count("/v2/x", "GET") == 2

    failing_client, failing_http, failing_sleeps = _client(
        submodule, [("GET", "/x", HttpError("peer reset", "failed"))], max_retries=1
    )
    with pytest.raises(submodule("errors").ZoomError) as excinfo:
        failing_client.request_json("GET", "/x")
    assert excinfo.value.reason == "network_error"
    assert failing_sleeps == [0.5]
    assert failing_http.count("/v2/x", "GET") == 2


def test_policy_refusal_stops_immediately_without_retry(submodule):
    client, http, sleeps = _client(
        submodule, [("GET", "/x", HttpError("blocked by policy", "refused"))]
    )
    with pytest.raises(submodule("errors").ZoomError) as excinfo:
        client.request_json("GET", "/x")
    assert excinfo.value.reason == "policy_refused"
    assert "blocked by policy" in str(excinfo.value)
    assert sleeps == []
    assert http.count("/v2/x", "GET") == 1


def test_policy_check_fetch_blocks_before_any_http(submodule):
    policy = FakePolicy(blocked_hosts={"api.zoom.us"})
    client, http, sleeps = _client(submodule, [("GET", "/x", json_response({}))], policy=policy)
    with pytest.raises(submodule("errors").ZoomError) as excinfo:
        client.request_json("GET", "/x")
    assert excinfo.value.reason == "policy_denied"
    assert "Blocked host: api.zoom.us" in str(excinfo.value)
    assert http.requests == []
    assert sleeps == []


def test_non_json_success_body_is_invalid_response(submodule):
    client, _, _ = _client(
        submodule, [("GET", "/x", text_response("<html>login</html>", status=200, content_type="text/html"))]
    )
    with pytest.raises(submodule("errors").ZoomError) as excinfo:
        client.request_json("GET", "/x")
    assert excinfo.value.reason == "invalid_response"


# ── downloads ----------------------------------------------------------------


def test_download_follows_zoom_redirect_and_keeps_auth_on_zoom_hosts(submodule):
    routes = [
        ("GET", "us02web.zoom.us/rec/download/placeholder-vtt", redirect_response("https://ssrweb.zoom.us/rec/download/signed-vtt?sig=abc")),
        ("GET", "ssrweb.zoom.us/rec/download/signed-vtt", text_response("WEBVTT\n\n1\n00:00:01.000 --> 00:00:02.000\nA: Hi\n", content_type="text/vtt")),
    ]
    client, http, sleeps = _client(submodule, routes)
    result = client.download("https://us02web.zoom.us/rec/download/placeholder-vtt")
    assert result["redirects"] == 1
    assert result["content_type"].startswith("text/vtt")
    assert b"WEBVTT" in result["body"]
    assert result["url"] == "https://ssrweb.zoom.us/rec/download/signed-vtt?sig=abc"
    downloads = [record for record in http.requests if record["path"].startswith("/rec/download/")]
    assert [record["headers"].get("authorization") for record in downloads] == [
        f"Bearer {TOKEN}",
        f"Bearer {TOKEN}",
    ]
    assert sleeps == []


def test_download_drops_auth_when_redirect_leaves_zoom_and_checks_each_hop(submodule):
    routes = [
        ("GET", "zoom.us/rec/download/placeholder", redirect_response("https://files.example.com/signed/transcript.vtt")),
        ("GET", "files.example.com/signed/transcript.vtt", text_response("WEBVTT\n\n1\n00:00:01.000 --> 00:00:02.000\nA: Hi\n", content_type="text/vtt")),
    ]
    client, http, _ = _client(submodule, routes)
    result = client.download("https://zoom.us/rec/download/placeholder")
    downloads = [record for record in http.requests if record["path"].startswith("/rec/download/") or record["path"].startswith("/signed/")]
    assert downloads[0]["headers"].get("authorization") == f"Bearer {TOKEN}"
    assert "authorization" not in downloads[1]["headers"]
    assert result["redirects"] == 1

    blocked_policy = FakePolicy(blocked_hosts={"files.example.com"})
    blocked_client, blocked_http, _ = _client(submodule, routes, policy=blocked_policy)
    with pytest.raises(submodule("errors").ZoomError) as excinfo:
        blocked_client.download("https://zoom.us/rec/download/placeholder")
    assert excinfo.value.reason == "policy_denied"
    assert "files.example.com" in str(excinfo.value)
    assert blocked_http.count("files.example.com") == 0


def test_download_rejects_too_many_redirects_and_unsafe_targets(submodule):
    loop_routes = [("GET", "/rec/download/loop", redirect_response("https://zoom.us/rec/download/loop?again=1"))]
    client, http, _ = _client(submodule, loop_routes)
    with pytest.raises(submodule("errors").ZoomError) as excinfo:
        client.download("https://zoom.us/rec/download/loop")
    assert excinfo.value.reason == "download_failed"
    assert "exceeded 5 redirects" in str(excinfo.value)
    assert http.count("/rec/download/loop") == 6

    for location in ("http://zoom.us/rec/download/plain", "https://user:pass@zoom.us/rec/download/x", "javascript:alert(1)"):
        bad_client, bad_http, _ = _client(
            submodule, [("GET", "/rec/download/start", redirect_response(location))]
        )
        with pytest.raises(submodule("errors").ZoomError) as excinfo:
            bad_client.download("https://zoom.us/rec/download/start")
        assert excinfo.value.reason == "download_failed"
        assert "unsupported URL" in str(excinfo.value)
        assert bad_http.count("/rec/download/start") == 1

    no_loc_client, _, _ = _client(submodule, [("GET", "/rec/download/start", redirect_response(""))])
    with pytest.raises(submodule("errors").ZoomError) as excinfo:
        no_loc_client.download("https://zoom.us/rec/download/start")
    assert excinfo.value.reason == "download_failed"
    assert "Location" in str(excinfo.value)


def test_download_refreshes_token_on_401_and_retries_429(submodule):
    tokens = _sequence(
        [
            json_response({"access_token": "dl-token-1", "expires_in": 3599}),
            json_response({"access_token": "dl-token-2", "expires_in": 3599}),
        ]
    )
    download = _sequence(
        [
            json_response(fixture_json("error_401.json"), status=401),
            json_response(fixture_json("error_429.json"), status=429, headers={"Retry-After": "2"}),
            text_response("WEBVTT\n\n1\n00:00:01.000 --> 00:00:02.000\nA: Hi\n"),
        ]
    )
    client, http, sleeps = _client(
        submodule,
        [("GET", "/rec/download/retry", download)],
        token_responses=tokens,
    )
    result = client.download("https://us02web.zoom.us/rec/download/retry")
    assert b"WEBVTT" in result["body"]
    assert sleeps == [2.0]
    assert http.count("zoom.us/oauth/token", "POST") == 2
    auth_headers = [
        record["headers"].get("authorization")
        for record in http.requests
        if record["path"].startswith("/rec/download/retry")
    ]
    assert auth_headers == ["Bearer dl-token-1", "Bearer dl-token-2", "Bearer dl-token-2"]


def test_download_404_maps_to_not_found(submodule):
    client, _, _ = _client(
        submodule, [("GET", "/rec/download/missing", json_response(fixture_json("error_404.json"), status=404))]
    )
    with pytest.raises(submodule("errors").ZoomError) as excinfo:
        client.download("https://us02web.zoom.us/rec/download/missing")
    assert excinfo.value.reason == "not_found"
    assert "HTTP 404" in str(excinfo.value)


# ── helpers ------------------------------------------------------------------


def test_encode_meeting_id_and_host_helpers(submodule):
    client = submodule("client")
    assert client.encode_meeting_id(97763643886) == "97763643886"
    assert client.encode_meeting_id("97763643886") == "97763643886"
    assert client.encode_meeting_id("aDYlohsHRtCd4ii1uC2+hA==") == "aDYlohsHRtCd4ii1uC2%252BhA%253D%253D"
    assert client.encode_meeting_id("/abc/def==") == "%252Fabc%252Fdef%253D%253D"
    assert client.is_zoom_host("https://zoom.us/oauth/token") is True
    assert client.is_zoom_host("https://api.zoom.us/v2/users/me") is True
    assert client.is_zoom_host("https://us02web.zoom.us/rec/download/x") is True
    assert client.is_zoom_host("https://zoom.us.evil.example/x") is False
    assert client.is_zoom_host("https://notzoom.us/x") is False
    assert client.header_value({"Content-Type": "text/vtt"}, "content-type") == "text/vtt"
    assert client.header_value(None, "location") is None


def test_parse_retry_after_seconds_and_http_date(submodule):
    client = submodule("client")
    assert client.parse_retry_after({"Retry-After": "12"}) == 12.0
    assert client.parse_retry_after({"retry-after": "0"}) == 0.0
    assert client.parse_retry_after({"Retry-After": "bogus"}) is None
    assert client.parse_retry_after({}) is None
    future = datetime.now(UTC) + timedelta(seconds=30)
    seconds = client.parse_retry_after({"Retry-After": format_datetime(future, usegmt=True)})
    assert seconds is not None and 0 <= seconds <= 31


def test_zoom_error_detail_handles_non_json_and_code_only(submodule):
    client = submodule("client")
    from hermes_sdk import HttpResponse

    detail, code = client.zoom_error_detail(HttpResponse(500, {}, b"<html>oops</html>"))
    assert "oops" in detail and code is None
    detail, code = client.zoom_error_detail(json_response({"code": 3001}))
    assert code == 3001 and "3001" in detail
    detail, code = client.zoom_error_detail(json_response({"reason": "bad thing", "error": "invalid_request"}))
    assert detail == "bad thing" and code is None
