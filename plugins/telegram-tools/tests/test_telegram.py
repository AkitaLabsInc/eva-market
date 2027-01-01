"""Offline tests for telegram-tools (fake Bot API HTTP)."""

from __future__ import annotations

import time

import pytest

from conftest import TOKEN, submodule
from hermes_sdk import CliResult, ToolError

CHAT = "-1001234567890"


def _updates(now: int):
    return [
        {"update_id": 700, "message": {"message_id": 1, "date": now, "chat": {"id": -100, "title": "Ops"},
                                       "from": {"id": 5, "first_name": "Alice", "username": "alice"},
                                       "text": "deploy done"}},
        {"update_id": 701, "message": {"message_id": 2, "date": now + 60, "chat": {"id": -100, "title": "Ops"},
                                       "from": {"id": 6, "first_name": "Bob"},
                                       "text": "copy that"}},
    ]


def test_chat_info(make_host, fake_http):
    fake_http.on("getChat", {"id": -100, "type": "supergroup", "title": "Ops", "description": "team chat"})
    fake_http.on("getChatMemberCount", 42)
    host = make_host()
    with host:
        out = host.call_tool("telegram_chat_info", {"chat": CHAT})
    assert out["title"] == "Ops" and out["member_count"] == 42
    assert fake_http.requests[0]["url"].endswith(f"/bot{TOKEN}/getChat")


def test_members_and_admin_fields(make_host, fake_http):
    fake_http.on("getChatAdministrators", [{"status": "administrator", "user": {"id": 5, "username": "alice", "first_name": "Alice"}}])
    fake_http.on("getChatMemberCount", 12)
    host = make_host()
    with host:
        out = host.call_tool("telegram_members", {"chat": CHAT})
    assert out["member_count"] == 12 and out["count"] == 1
    assert out["administrators"][0]["user_id"] == 5
    assert out["administrators"][0]["status"] == "administrator"


def test_send_splits_long_text(make_host, fake_http):
    fake_http.on("sendMessage", lambda body: {"message_id": 100 + len(body["text"]), "chat": {"id": -100}})
    long_text = "\n".join(f"line {i} " + "x" * 80 for i in range(120))  # > 4096 chars
    host = make_host()
    with host:
        out = host.call_tool("telegram_send", {"chat": CHAT, "text": long_text})
    assert out["chunks"] >= 2 and len(fake_http.requests) == out["chunks"]
    assert all(len(r["json"]["text"]) <= 4096 for r in fake_http.requests)
    assert all(r["json"]["chat_id"] == CHAT for r in fake_http.requests)


def test_send_parse_mode_and_reply(make_host, fake_http):
    fake_http.on("sendMessage", {"message_id": 7, "chat": {"id": -100}})
    host = make_host()
    with host:
        out = host.call_tool("telegram_send", {"chat": CHAT, "text": "hi", "parse_mode": "HTML", "reply_to": 5})
    assert out["sent"][0]["message_id"] == 7
    body = fake_http.requests[0]["json"]
    assert body["parse_mode"] == "HTML" and body["reply_to_message_id"] == 5


def test_send_empty_text_is_toolerror(make_host, fake_http):
    host = make_host()
    with host:
        out = host.call_tool("telegram_send", {"chat": CHAT, "text": ""})
    assert isinstance(out, ToolError) and out.details.get("reason") == "invalid_input"


def test_poll_option_validation_and_send(make_host, fake_http):
    fake_http.on("sendPoll", {"message_id": 9, "poll": {"id": "p1"}})
    host = make_host()
    with host:
        bad = host.call_tool("telegram_poll", {"chat": CHAT, "question": "Q", "options": ["only"]})
        good = host.call_tool("telegram_poll", {"chat": CHAT, "question": "Lunch?", "options": ["Pizza", "Tacos"]})
    assert isinstance(bad, ToolError)
    assert good["poll_id"] == "p1"
    assert fake_http.requests[0]["json"]["options"] == ["Pizza", "Tacos"]


def test_manage_pin_and_title(make_host, fake_http):
    fake_http.on("pinChatMessage", True)
    fake_http.on("setChatTitle", True)
    fake_http.on("createChatInviteLink", {"invite_link": "https://t.me/+abc", "name": "x"})
    host = make_host()
    with host:
        missing = host.call_tool("telegram_manage", {"action": "pin", "chat": CHAT})
        pinned = host.call_tool("telegram_manage", {"action": "pin", "chat": CHAT, "message_id": 3})
        title = host.call_tool("telegram_manage", {"action": "set_title", "chat": CHAT, "title": "Renamed"})
        link = host.call_tool("telegram_manage", {"action": "create_invite_link", "chat": CHAT})
    assert isinstance(missing, ToolError) and missing.details.get("reason") == "invalid_input"
    assert pinned["ok"] is True and title["ok"] is True
    assert link["invite_link"] == "https://t.me/+abc"


def test_digest_drains_updates_once(make_host, fake_http):
    now = int(time.time())
    calls = {"n": 0}

    def updates(body):
        calls["n"] += 1
        return _updates(now) if calls["n"] == 1 else []

    fake_http.on("getUpdates", updates)
    host = make_host()
    with host:
        first = host.call_tool("telegram_digest", {})
        second = host.call_tool("telegram_digest", {})
    assert first["stored"] == 2 and first["total"] == 2
    assert second["stored"] == 0 and second["total"] == 2
    # offset advanced past the last update id
    assert fake_http.requests[-1]["json"]["offset"] == 702


def test_export_is_day_grouped_markdown(make_host, fake_http):
    now = int(time.time())
    fake_http.on("getUpdates", lambda body: _updates(now) if not fake_http.requests[:-1] else [])
    host = make_host()
    with host:
        host.call_tool("telegram_digest", {})
        out = host.call_tool("telegram_export", {"since_days": 7})
    assert out["count"] == 2 and len(out["events"]) == 2
    assert "## 20" in out["markdown"] and "- " in out["markdown"]
    assert "alice: deploy done" in out["markdown"] or "@alice: deploy done" in out["markdown"]


def test_rate_limit_error_maps_details(make_host, fake_http):
    fake_http.on("sendMessage", {"ok": False, "error_code": 429, "description": "Too Many Requests",
                                 "parameters": {"retry_after": 7}})
    host = make_host()
    with host:
        out = host.call_tool("telegram_send", {"chat": CHAT, "text": "hi"})
    assert isinstance(out, ToolError)
    assert out.details.get("reason") == "rate_limited" and out.details.get("retry_after") == 7


def test_missing_token_is_not_configured(make_host, fake_http, monkeypatch):
    monkeypatch.delenv("EVA_TELEGRAM_BOT_TOKEN", raising=False)
    host = make_host(secrets={})
    with host:
        out = host.call_tool("telegram_chat_info", {"chat": CHAT})
    assert isinstance(out, ToolError) and out.details.get("reason") == "not_configured"
    assert "EVA_TELEGRAM_BOT_TOKEN" in out.message


def test_cli_help_and_send(make_host, fake_http):
    fake_http.on("sendMessage", {"message_id": 5, "chat": {"id": -100}})
    host = make_host()
    with host:
        root = host.run_command("telegram", [])
        assert isinstance(root, CliResult) and root.status == 0 and "telegram" in root.text.lower()
        sent = host.run_command("telegram send", [CHAT, "hello"])
        assert sent.status == 0 and "sent 1" in sent.text


def test_split_message_hard_limit():
    bot = submodule("bot")
    chunks = bot.split_message("a" * 9000)
    assert len(chunks) == 3 and all(len(c) <= 4096 for c in chunks)
    assert bot.split_message("") == []
