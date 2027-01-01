"""Offline tests for teams-tools (fake Graph HTTP)."""

from __future__ import annotations

import json

import pytest

from hermes_sdk import CliResult, HttpResponse, ToolError

TEAM_ID = "11111111-2222-3333-4444-555555555555"
CHANNEL_ID = "19:abc@thread.tacv2"

TEAMS = {"value": [{"id": TEAM_ID, "displayName": "Engineering", "description": "Eng team"}]}
CHANNELS = {"value": [{"id": CHANNEL_ID, "displayName": "General", "description": "chat",
                       "membershipType": "standard"}]}
MESSAGES = {"value": [
    {"id": "m2", "createdDateTime": "2026-12-31T15:04:05Z", "replyToId": None, "importance": "normal",
     "webUrl": "https://teams.microsoft.com/l/message/m2",
     "from": {"user": {"displayName": "Alice"}},
     "body": {"contentType": "html", "content": "<p>Deploy done &amp; verified</p>"}},
    {"id": "m1", "createdDateTime": "2026-12-30T09:00:00Z", "replyToId": None, "importance": "high",
     "webUrl": "https://teams.microsoft.com/l/message/m1",
     "from": {"user": {"displayName": "Bob"}},
     "body": {"contentType": "text", "content": "Kickoff notes"}},
]}


def _token(_body, _url):
    return {"access_token": "tok-123", "expires_in": 3600, "token_type": "Bearer"}


def _wire(fake_http):
    fake_http.on("POST", "login.microsoftonline.com", _token)
    fake_http.on("GET", "/teams?$select=", TEAMS)
    fake_http.on("GET", f"/teams/{TEAM_ID}/channels", CHANNELS)
    fake_http.on("GET", f"/teams/{TEAM_ID}/channels/{CHANNEL_ID}/messages", MESSAGES)
    fake_http.on("POST", f"/teams/{TEAM_ID}/channels/{CHANNEL_ID}/messages", {"id": "m3", "createdDateTime": "2027-01-01T00:00:00Z",
                                                              "webUrl": "https://teams.microsoft.com/l/message/m3"})


def test_token_request_and_teams_list(make_host, fake_http):
    _wire(fake_http)
    host = make_host()
    with host:
        out = host.call_tool("teams_list", {})
    assert out["count"] == 1 and out["teams"][0]["name"] == "Engineering"
    token_req = fake_http.requests[0]
    assert "login.microsoftonline.com/tenant-1/oauth2/v2.0/token" in token_req["url"]
    body = token_req["content"].decode()
    assert "grant_type=client_credentials" in body and "client_id=client-1" in body
    assert "client_secret=secret-1" in body
    graph_req = fake_http.requests[1]
    assert graph_req["headers"]["Authorization"] == "Bearer tok-123"


def test_channels_by_team_name(make_host, fake_http):
    _wire(fake_http)
    host = make_host()
    with host:
        out = host.call_tool("teams_channels", {"team": "Engineering"})
    assert out["team"]["id"] == TEAM_ID
    assert out["channels"][0]["name"] == "General" and out["count"] == 1


def test_messages_plain_text_and_order(make_host, fake_http):
    _wire(fake_http)
    host = make_host()
    with host:
        out = host.call_tool("teams_messages", {"team": "Engineering", "channel": "General"})
    assert out["count"] == 2
    assert [m["id"] for m in out["messages"]] == ["m1", "m2"]  # sorted by created
    last = out["messages"][-1]
    assert last["from"] == "Alice" and last["text"] == "Deploy done & verified"


def test_send_message_and_reply(make_host, fake_http):
    _wire(fake_http)
    host = make_host()
    with host:
        out = host.call_tool("teams_send", {"team": TEAM_ID, "channel": CHANNEL_ID, "text": "hello"})
        host.call_tool("teams_send", {"team": TEAM_ID, "channel": CHANNEL_ID, "text": "reply", "reply_to": "m1"})
    assert out["sent"]["id"] == "m3"
    sent = [r for r in fake_http.requests if r["method"] == "POST" and "messages" in r["url"]]
    assert sent[0]["json"]["body"]["content"] == "hello"
    assert sent[1]["url"].endswith("/messages/m1/replies")


def test_export_markdown_day_grouped(make_host, fake_http):
    _wire(fake_http)
    host = make_host()
    with host:
        out = host.call_tool("teams_export", {"team": "Engineering", "channel": "General", "since_days": 7})
    assert out["count"] == 2 and len(out["events"]) == 2
    assert "## 2026-12-30" in out["markdown"] and "## 2026-12-31" in out["markdown"]
    assert "Alice: Deploy done & verified" in out["markdown"]


def test_missing_credentials_not_configured(make_host, fake_http):
    host = make_host(secrets={})
    with host:
        out = host.call_tool("teams_list", {})
    assert isinstance(out, ToolError) and out.details.get("reason") == "not_configured"
    assert "MSGRAPH_TENANT_ID" in out.message


def test_forbidden_maps_reason(make_host, fake_http):
    fake_http.on("POST", "login.microsoftonline.com", _token)
    fake_http.on("GET", "/teams?$select=", HttpResponse(
        status=403, headers={},
        body=json.dumps({"error": {"code": "Authorization_RequestDenied", "message": "Insufficient privileges"}}).encode(),
    ))
    host = make_host()
    with host:
        out = host.call_tool("teams_list", {})
    assert isinstance(out, ToolError)
    assert out.details.get("reason") == "forbidden" and "Insufficient privileges" in out.message


def test_429_maps_rate_limit(make_host, fake_http):
    fake_http.on("POST", "login.microsoftonline.com", _token)
    fake_http.on("GET", "/teams?$select=", HttpResponse(status=429, headers={"Retry-After": "5"}, body=b"{}"))
    host = make_host()
    with host:
        out = host.call_tool("teams_list", {})
    assert isinstance(out, ToolError)
    assert out.details.get("reason") == "rate_limited" and out.details.get("retry_after") == 5


def test_unknown_team_not_found(make_host, fake_http):
    _wire(fake_http)
    host = make_host()
    with host:
        out = host.call_tool("teams_channels", {"team": "Nope"})
    assert isinstance(out, ToolError) and out.details.get("reason") == "not_found"


def test_cli_list(make_host, fake_http):
    _wire(fake_http)
    host = make_host()
    with host:
        root = host.run_command("teams", [])
        assert isinstance(root, CliResult) and root.status == 0
        listed = host.run_command("teams list", [])
        assert listed.status == 0 and TEAM_ID in listed.text and "Engineering" in listed.text
