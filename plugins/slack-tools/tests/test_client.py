"""Offline tests for the Slack Web API transport: envelopes, error mapping and rate limits."""

from __future__ import annotations

import pytest
from conftest import (
    BOT_TOKEN,
    USER_TOKEN,
    FakeSlackHttp,
    fixture_json,
    json_response,
    rate_limit_response,
    submodule,
    text_response,
)
from hermes_sdk import HttpError
from hermes_sdk.testing import FakeServices


@pytest.fixture
def make_client():
    created = []

    def _build(handlers, *, max_wait: float = 15.0):
        http = FakeSlackHttp(handlers)
        fake = FakeServices(http=http)
        created.append(fake)
        sleeps: list[float] = []
        client = submodule("slack_client").SlackClient(
            fake.to_services(),
            sleep=sleeps.append,
            rate_limit_max_wait=max_wait,
            timeout=20.0,
        )
        return client, http, sleeps

    yield _build
    for fake in created:
        try:
            fake.dispose()
        except Exception:
            pass


def _error():
    return submodule("slack_client").SlackError


# ── request shape ───────────────────────────────────────────────────────────


def test_get_sends_bearer_token_and_query_params(make_client):
    client, http, _ = make_client(
        {"users.list": lambda params, body: json_response(fixture_json("users_list_page1.json"))}
    )
    result = client.get(
        "users.list",
        {"limit": 10, "cursor": "abc", "exclude_archived": False},
        token=BOT_TOKEN,
    )
    assert result["ok"] is True
    request = http.requests[0]
    assert request["http_method"] == "GET"
    assert request["method"] == "users.list"
    assert request["url"].startswith("https://slack.com/api/users.list?")
    assert request["params"] == {"limit": "10", "cursor": "abc", "exclude_archived": "false"}
    assert request["headers"]["Authorization"] == f"Bearer {BOT_TOKEN}"
    assert request["headers"]["Accept"] == "application/json"
    assert request["headers"]["User-Agent"].startswith("EvaSlackTools/")
    assert request["timeout"] == 20.0
    assert BOT_TOKEN not in request["url"]
    assert BOT_TOKEN not in request["query"]


def test_post_json_sends_json_body_and_content_type(make_client):
    client, http, _ = make_client(
        {"chat.postMessage": lambda params, body: json_response(fixture_json("chat_post_message.json"))}
    )
    payload = {"channel": "C012AB3CD", "text": "hello *team*"}
    result = client.post_json("chat.postMessage", payload, token=BOT_TOKEN)
    assert result["ok"] is True
    request = http.requests[0]
    assert request["http_method"] == "POST"
    assert request["url"] == "https://slack.com/api/chat.postMessage"
    assert request["json"] == payload
    assert request["headers"]["Content-Type"].startswith("application/json")
    assert request["headers"]["Authorization"] == f"Bearer {BOT_TOKEN}"


def test_user_token_is_used_when_given(make_client):
    client, http, _ = make_client(
        {"search.messages": lambda params, body: json_response(fixture_json("search_messages.json"))}
    )
    client.get("search.messages", {"query": "launch"}, token=USER_TOKEN)
    assert http.requests[0]["headers"]["Authorization"] == f"Bearer {USER_TOKEN}"


# ── ok:false envelope → SlackError ──────────────────────────────────────────


def test_missing_scope_error_names_needed_and_hint(make_client):
    client, _, _ = make_client({"conversations.list": json_response(fixture_json("error_missing_scope.json"))})
    with pytest.raises(_error()) as info:
        client.get("conversations.list", {"types": "public_channel,private_channel"}, token=BOT_TOKEN)
    err = info.value
    assert err.reason == "missing_scope"
    assert err.slack_error == "missing_scope"
    assert err.needed == "groups:read"
    assert err.provided == "channels:read,chat:write,users:read"
    text = str(err)
    assert "missing a required scope" in text
    assert "groups:read" in text
    assert "needed groups:read" in text
    assert "groups:read to list private channels" in text
    details = err.details()
    assert details["reason"] == "missing_scope"
    assert details["needed"] == "groups:read"
    assert details["status"] == 200


def test_missing_scope_on_search_points_at_user_token(make_client):
    client, _, _ = make_client(
        {
            "search.messages": json_response(
                {"ok": False, "error": "missing_scope", "needed": "search:read"}
            )
        }
    )
    with pytest.raises(_error()) as info:
        client.get("search.messages", {"query": "launch"}, token=USER_TOKEN)
    text = str(info.value)
    assert info.value.reason == "missing_scope"
    assert "search:read" in text
    assert "EVA_SLACK_USER_TOKEN" in text


@pytest.mark.parametrize(
    ("error_code", "reason", "needle"),
    [
        ("not_in_channel", "not_in_channel", "/invite"),
        ("invalid_auth", "invalid_auth", "EVA_SLACK_BOT_TOKEN"),
        ("token_revoked", "invalid_auth", "token_revoked"),
        ("account_inactive", "invalid_auth", "account_inactive"),
        ("channel_not_found", "channel_not_found", "slack_channels"),
        ("thread_not_found", "thread_not_found", "thread"),
        ("user_not_found", "user_not_found", "user"),
        ("is_archived", "is_archived", "archived"),
        ("no_text", "invalid_arguments", "no_text"),
        ("msg_too_long", "invalid_arguments", "msg_too_long"),
        ("invalid_cursor", "invalid_arguments", "invalid_cursor"),
        ("service_unavailable", "unavailable", "service_unavailable"),
        ("some_new_slack_error", "api_error", "some_new_slack_error"),
    ],
)
def test_api_envelope_errors_map_to_reasons(make_client, error_code, reason, needle):
    client, _, _ = make_client({"conversations.history": {"ok": False, "error": error_code}})
    with pytest.raises(_error()) as info:
        client.get("conversations.history", {"channel": "C012AB3CD"}, token=BOT_TOKEN)
    err = info.value
    assert err.reason == reason
    assert err.slack_error == error_code
    assert needle in str(err)
    assert BOT_TOKEN not in str(err)


def test_invalid_auth_on_search_names_user_token(make_client):
    client, _, _ = make_client({"search.messages": fixture_json("error_invalid_auth.json")})
    with pytest.raises(_error()) as info:
        client.get("search.messages", {"query": "launch"}, token=USER_TOKEN)
    assert info.value.reason == "invalid_auth"
    assert "EVA_SLACK_USER_TOKEN" in str(info.value)


# ── HTTP-level failures ─────────────────────────────────────────────────────


def test_http_5xx_and_redirect_and_parse_errors(make_client):
    client, _, _ = make_client({"users.list": text_response("upstream down", 503)})
    with pytest.raises(_error()) as info:
        client.get("users.list", None, token=BOT_TOKEN)
    assert info.value.reason == "unavailable"
    assert "HTTP 503" in str(info.value)
    assert "upstream down" in str(info.value)

    client, _, _ = make_client({"users.list": text_response("", 302)})
    with pytest.raises(_error()) as info:
        client.get("users.list", None, token=BOT_TOKEN)
    assert info.value.reason == "unavailable"
    assert "unexpected redirect" in str(info.value)
    assert "302" in str(info.value)

    client, _, _ = make_client({"users.list": text_response("not json", 200)})
    with pytest.raises(_error()) as info:
        client.get("users.list", None, token=BOT_TOKEN)
    assert info.value.reason == "parse"
    assert "not valid JSON" in str(info.value)

    client, _, _ = make_client({"users.list": json_response([1, 2, 3], 200)})
    with pytest.raises(_error()) as info:
        client.get("users.list", None, token=BOT_TOKEN)
    assert info.value.reason == "parse"
    assert "expected a JSON object" in str(info.value)


def test_non_2xx_json_envelope_is_mapped(make_client):
    client, _, _ = make_client(
        {"conversations.history": json_response(fixture_json("error_channel_not_found.json"), 404)}
    )
    with pytest.raises(_error()) as info:
        client.get("conversations.history", {"channel": "C0NOPE000"}, token=BOT_TOKEN)
    assert info.value.reason == "channel_not_found"
    assert info.value.status == 404


def test_http_error_refused_maps_to_blocked_and_failed_to_unavailable(make_client):
    client, _, _ = make_client({"users.list": HttpError("refused by policy", reason="refused")})
    with pytest.raises(_error()) as info:
        client.get("users.list", None, token=BOT_TOKEN)
    assert info.value.reason == "blocked"
    assert "refused by policy" in str(info.value)

    client, _, _ = make_client({"users.list": HttpError("connection reset", reason="failed")})
    with pytest.raises(_error()) as info:
        client.get("users.list", None, token=BOT_TOKEN)
    assert info.value.reason == "unavailable"
    assert "connection reset" in str(info.value)

    client, _, _ = make_client({"users.list": RuntimeError("boom")})
    with pytest.raises(_error()) as info:
        client.get("users.list", None, token=BOT_TOKEN)
    assert info.value.reason == "unavailable"
    assert "RuntimeError" in str(info.value)


def test_oversized_body_is_reported():
    huge = b"x" * (10 * 1024 * 1024 + 1)
    http = FakeSlackHttp({"users.list": lambda params, body: json_response(huge, 200)})
    fake = FakeServices(http=http)
    try:
        client = submodule("slack_client").SlackClient(fake.to_services())
        with pytest.raises(_error()) as info:
            client.get("users.list", None, token=BOT_TOKEN)
        assert info.value.reason == "unavailable"
        assert "10 MiB" in str(info.value)
    finally:
        fake.dispose()


def test_missing_services_http_is_blocked():
    client = submodule("slack_client").SlackClient(None)
    with pytest.raises(_error()) as info:
        client.get("users.list", None, token=BOT_TOKEN)
    assert info.value.reason == "blocked"
    assert "services.http" in str(info.value)


# ── 429 Retry-After ─────────────────────────────────────────────────────────


def test_rate_limit_waits_and_retries_once_then_succeeds(make_client):
    calls = {"n": 0}

    def handler(params, body):
        calls["n"] += 1
        if calls["n"] == 1:
            return rate_limit_response(3)
        return json_response(fixture_json("users_list_page1.json"))

    client, http, sleeps = make_client({"users.list": handler}, max_wait=15)
    result = client.get("users.list", {"limit": 5}, token=BOT_TOKEN)
    assert result["ok"] is True
    assert sleeps == [3.0]
    assert http.count("users.list") == 2


def test_rate_limit_over_cap_reports_without_waiting(make_client):
    client, http, sleeps = make_client({"users.list": rate_limit_response(120)}, max_wait=15)
    with pytest.raises(_error()) as info:
        client.get("users.list", None, token=BOT_TOKEN)
    err = info.value
    assert err.reason == "rate_limited"
    assert err.retry_after == 120
    assert err.details()["retry_after"] == 120
    assert "retry after 120 second(s)" in str(err)
    assert "rate_limit_max_wait_seconds" in str(err)
    assert sleeps == []
    assert http.count("users.list") == 1


def test_rate_limit_zero_wait_setting_reports_immediately(make_client):
    client, http, sleeps = make_client({"users.list": rate_limit_response(1)}, max_wait=0)
    with pytest.raises(_error()) as info:
        client.get("users.list", None, token=BOT_TOKEN)
    assert info.value.reason == "rate_limited"
    assert info.value.retry_after == 1
    assert sleeps == []
    assert http.count("users.list") == 1


def test_rate_limit_twice_raises_with_latest_retry_after(make_client):
    responses = [rate_limit_response(2), rate_limit_response(7)]

    def handler(params, body):
        return responses.pop(0)

    client, http, sleeps = make_client({"users.list": handler}, max_wait=15)
    with pytest.raises(_error()) as info:
        client.get("users.list", None, token=BOT_TOKEN)
    assert info.value.reason == "rate_limited"
    assert info.value.retry_after == 7
    assert sleeps == [2.0]
    assert http.count("users.list") == 2


def test_ok_false_ratelimited_with_retry_after_header_retries(make_client):
    calls = {"n": 0}

    def handler(params, body):
        calls["n"] += 1
        if calls["n"] == 1:
            return HttpResponse_ok_ratelimited()
        return json_response(fixture_json("users_list_page1.json"))

    client, http, sleeps = make_client({"users.list": handler}, max_wait=15)
    result = client.get("users.list", None, token=BOT_TOKEN)
    assert result["ok"] is True
    assert sleeps == [1.0]
    assert http.count("users.list") == 2


def HttpResponse_ok_ratelimited():
    return json_response(fixture_json("error_ratelimited.json"), headers={"Retry-After": "1"})


# ── token scrubbing helper ──────────────────────────────────────────────────


def test_scrub_tokens_replaces_literal_tokens():
    mod = submodule("slack_client")
    text = f"bad {BOT_TOKEN} and {USER_TOKEN}"
    cleaned = mod.scrub_tokens(text, (BOT_TOKEN, USER_TOKEN))
    assert BOT_TOKEN not in cleaned
    assert USER_TOKEN not in cleaned
    assert cleaned.count("[REDACTED]") == 2
