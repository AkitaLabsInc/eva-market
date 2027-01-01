"""Offline tests for the SDK tool and CLI surface through TestHost."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from conftest import (
    BOT_ENV,
    BOT_TOKEN,
    PAGE2_CHANNELS,
    T1,
    USER_ENV,
    fixture_json,
    json_response,
    slack_http,
)
from hermes_sdk import ToolError
from hermes_sdk.commands import CliCommand
from hermes_sdk.tools import ArgumentError

TOOL_NAMES = {
    "slack_channels",
    "slack_users",
    "slack_history",
    "slack_thread",
    "slack_search",
    "slack_post",
    "slack_export",
}
CLI_NAMES = {
    "slack",
    "slack channels",
    "slack users",
    "slack history",
    "slack thread",
    "slack search",
    "slack post",
    "slack export",
}


# ── declarations ────────────────────────────────────────────────────────────


def test_tools_and_cli_are_declared(plugin_module):
    tools = {tool.name: tool for tool in plugin_module.plugin.tools}
    assert set(tools) == TOOL_NAMES
    assert all(tool.toolset == "slack" for tool in tools.values())
    cli_names = {
        ext.name for ext in plugin_module.plugin.extensions if isinstance(ext, CliCommand)
    }
    assert CLI_NAMES <= cli_names
    for model in (
        plugin_module.ChannelsParams,
        plugin_module.UsersParams,
        plugin_module.HistoryParams,
        plugin_module.ThreadParams,
        plugin_module.SearchParams,
        plugin_module.PostParams,
        plugin_module.ExportParams,
    ):
        assert issubclass(model, plugin_module.ToolParams)
    assert set(tools["slack_post"].schema["parameters"]["properties"]) == {
        "channel",
        "text",
        "thread_ts",
    }
    assert set(tools["slack_history"].schema["parameters"]["properties"]) == {
        "channel",
        "oldest",
        "latest",
        "limit",
        "cursor",
    }
    assert set(tools["slack_export"].schema["parameters"]["properties"]) == {
        "channel",
        "oldest",
        "latest",
        "path",
        "include_replies",
        "max_messages",
    }
    assert set(tools["slack_search"].schema["parameters"]["properties"]) == {
        "query",
        "limit",
        "sort",
        "sort_dir",
        "page",
        "cursor",
    }


def test_tools_are_available_through_host(plugin_module, make_host):
    host = make_host()
    with host:
        for name in sorted(TOOL_NAMES):
            assert host.is_tool_available(name) is True


# ── tools through TestHost ──────────────────────────────────────────────────


def test_tool_slack_channels(plugin_module, make_host):
    host = make_host()
    with host:
        result = host.call_tool("slack_channels", {"limit": 10})
        assert result["count"] == 3
        assert result["next_cursor"] == PAGE2_CHANNELS
        assert result["channels"][0]["name"] == "general"
        assert result["channels"][0]["member_count"] == 12
        with pytest.raises(ArgumentError):
            host.call_tool("slack_channels", {"bogus": 1})
        with pytest.raises(ArgumentError):
            host.call_tool("slack_channels", {"limit": "ten"})


def test_tool_slack_users_and_history(plugin_module, make_host):
    host = make_host()
    with host:
        users = host.call_tool("slack_users", {})
        assert users["count"] == 2
        assert users["users"][1]["email"] == "alice@acme.example.com"
        history = host.call_tool(
            "slack_history",
            {"channel": "general", "oldest": "2026-12-01", "latest": "2026-12-02"},
        )
        assert history["channel"]["id"] == "C012AB3CD"
        assert history["count"] == 3
        assert history["messages"][1]["user_name"] == "Alice Chen"
        assert history["messages"][1]["text"].startswith("Day two update")
        with pytest.raises(ArgumentError):
            host.call_tool("slack_history", {})
        with pytest.raises(ArgumentError):
            host.call_tool("slack_history", {"channel": "general", "limit": "5"})


def test_tool_slack_thread(plugin_module, make_host):
    host = make_host()
    with host:
        result = host.call_tool("slack_thread", {"channel": "general", "ts": T1})
        assert result["parent"]["ts"] == T1
        assert result["parent"]["user_name"] == "Alice Chen"
        assert [r["user_name"] for r in result["replies"]] == ["Bob Smith", "Alice Chen"]
        assert result["count"] == 2
        with pytest.raises(ArgumentError):
            host.call_tool("slack_thread", {"channel": "general"})


def test_tool_slack_search_only_bot_token_is_a_clear_toolerror(plugin_module, make_host):
    host = make_host(secrets={BOT_ENV: BOT_TOKEN})
    with host:
        result = host.call_tool("slack_search", {"query": "launch"})
    assert isinstance(result, ToolError)
    assert result.details["reason"] == "missing_user_token"
    assert "EVA_SLACK_USER_TOKEN" in result.message
    assert "search:read" in result.message


def test_tool_slack_search_with_user_token(plugin_module, make_host):
    http = slack_http()
    host = make_host(http=http)
    with host:
        result = host.call_tool("slack_search", {"query": "launch", "limit": 2})
    assert result["count"] == 2
    assert result["total"] == 5
    assert result["next_cursor"] == "search-page-2"
    assert result["messages"][0]["user_name"] == "Alice Chen"
    assert http.calls("search.messages")[0]["headers"]["Authorization"].startswith("Bearer xoxp-")


def test_tool_slack_history_maps_not_in_channel_to_toolerror(plugin_module, make_host):
    http = slack_http(
        **{
            "conversations.history": lambda params, body: json_response(
                fixture_json("error_not_in_channel.json")
            )
        }
    )
    host = make_host(http=http)
    with host:
        result = host.call_tool("slack_history", {"channel": "general"})
    assert isinstance(result, ToolError)
    assert result.details["reason"] == "not_in_channel"
    assert result.details["slack_error"] == "not_in_channel"
    assert "/invite" in result.message


def test_tool_slack_post_validates_and_returns_toolerror(plugin_module, make_host):
    host = make_host()
    with host:
        blank = host.call_tool("slack_post", {"channel": "general", "text": "   "})
        posted = host.call_tool(
            "slack_post", {"channel": "project-falcon", "text": "Launch checklist is green."}
        )
    assert isinstance(blank, ToolError)
    assert blank.details["reason"] == "invalid_arguments"
    assert posted["ok"] is True
    assert posted["channel"] == "C0FALCON99"
    assert posted["channel_name"] == "project-falcon"
    assert posted["ts"] == "1796208600.000900"


def test_tool_slack_export_inline_and_to_path(plugin_module, make_host, tmp_path):
    host = make_host()
    target = tmp_path / "out" / "general-export.md"
    with host:
        inline = host.call_tool(
            "slack_export",
            {"channel": "general", "oldest": "2026-12-01", "latest": "2026-12-02"},
        )
        written = host.call_tool(
            "slack_export",
            {"channel": "general", "path": str(target), "max_messages": 3},
        )
    assert inline["message_count"] == 5
    assert "## 2026-12-01 (Tuesday)" in inline["markdown"]
    assert inline["json"]["schema"] == "eva.slack-export/1"
    assert written["written"] is True
    assert written["path"] == str(target.resolve())
    assert written["json_path"] == str(target.with_suffix(".json").resolve())
    assert "markdown" not in written
    assert Path(written["path"]).exists()
    assert Path(written["json_path"]).exists()
    assert written["message_count"] == 3


# ── CLI through TestHost ────────────────────────────────────────────────────


def test_cli_root_help(plugin_module, make_host):
    host = make_host()
    with host:
        result = host.run_command("slack", [])
    assert result.status == 0
    for word in ("channels", "users", "history", "thread", "search", "post", "export"):
        assert word in result.text
    assert "EVA_SLACK_BOT_TOKEN" in result.text


def test_cli_channels_and_users(plugin_module, make_host):
    host = make_host()
    with host:
        channels = host.run_command("slack channels", ["--limit", "10"])
        channels_json = host.run_command("slack channels", ["--json"])
        users = host.run_command("slack users", [])
        users_json = host.run_command("slack users", ["--json"])
    assert channels.status == 0
    assert "3 channel(s):" in channels.text
    assert "C012AB3CD" in channels.text
    assert "#general" in channels.text
    assert "public" in channels.text and "12 members" in channels.text
    assert "Next cursor: channels-page-2" in channels.text
    assert json.loads(channels_json.text)["count"] == 3
    assert users.status == 0
    assert "2 user(s):" in users.text
    assert "alice" in users.text and "Alice Chen" in users.text
    assert "<alice@acme.example.com>" in users.text
    assert json.loads(users_json.text)["next_cursor"] == "users-page-2"


def test_cli_history_and_thread(plugin_module, make_host):
    host = make_host()
    with host:
        history = host.run_command(
            "slack history", ["general", "--oldest", "2026-12-01", "--latest", "2026-12-02"]
        )
        history_json = host.run_command("slack history", ["general", "--json"])
        thread = host.run_command("slack thread", ["general", T1])
    assert history.status == 0
    assert "#general — 3 message(s)" in history.text
    assert "[2026-12-02 10:30] Alice Chen: Day two update: three items open, one blocker (vendor contract)." in history.text
    assert "Next cursor: hist-page-2" in history.text
    parsed = json.loads(history_json.text)
    assert parsed["count"] == 3
    assert parsed["next_cursor"] == "hist-page-2"
    assert thread.status == 0
    assert "thread 1796115600.000100: 2 repl(ies)" in thread.text
    assert "[2026-12-01 09:00] Alice Chen: Morning team!" in thread.text
    assert "[2026-12-01 09:02] Bob Smith: Checklist is in the shared drive; I added owners." in thread.text


def test_cli_history_error_status(plugin_module, make_host):
    host = make_host()
    with host:
        result = host.run_command("slack history", ["no-such-channel"])
    assert result.status == 1
    assert "No Slack channel named '#no-such-channel'" in result.text
    assert "slack_channels" in result.text


def test_cli_search_requires_user_token_and_works_with_it(plugin_module, make_host):
    host = make_host(secrets={BOT_ENV: BOT_TOKEN})
    with host:
        missing = host.run_command("slack search", ["launch"])
    assert missing.status == 1
    assert "EVA_SLACK_USER_TOKEN" in missing.text
    assert "search:read" in missing.text

    host2 = make_host()
    with host2:
        result = host2.run_command("slack search", ["launch", "--limit", "2", "--sort", "timestamp"])
        result_json = host2.run_command("slack search", ["launch", "--json"])
    assert result.status == 0
    assert "Search 'launch': 2 of 5 match(es)" in result.text
    assert "[2026-12-02 10:30] #general — Alice Chen: Day two update" in result.text
    assert "https://acme.slack.com/archives/C012AB3CD/p1796207400000700" in result.text
    assert json.loads(result_json.text)["total"] == 5


def test_cli_post(plugin_module, make_host):
    http = slack_http()
    host = make_host(http=http)
    with host:
        result = host.run_command(
            "slack post", ["project-falcon", "Launch checklist is green."]
        )
        result_json = host.run_command(
            "slack post", ["C0FALCON99", "In thread", "--thread-ts", T1, "--json"]
        )
    assert result.status == 0
    assert "Posted to #project-falcon (C0FALCON99): ts 1796208600.000900" in result.text
    assert json.loads(result_json.text)["thread_ts"] == T1
    assert http.calls("chat.postMessage")[0]["json"]["channel"] == "C0FALCON99"


def test_cli_post_blank_text_fails_with_status(plugin_module, make_host):
    host = make_host()
    with host:
        result = host.run_command("slack post", ["general", "   "])
    assert result.status == 1
    assert "cannot be blank" in result.text


def test_cli_export_inline_and_to_out(plugin_module, make_host, tmp_path):
    host = make_host()
    out = tmp_path / "cli-export.md"
    with host:
        inline = host.run_command(
            "slack export", ["general", "--oldest", "2026-12-01", "--latest", "2026-12-02"]
        )
        written = host.run_command("slack export", ["general", "--out", str(out), "--include-replies"])
        as_json = host.run_command(
            "slack export", ["general", "--oldest", "2026-12-01", "--latest", "2026-12-02", "--json"]
        )
    assert inline.status == 0
    assert inline.text.startswith("# #general — Slack export")
    assert "## 2026-12-01 (Tuesday)" in inline.text
    assert "**Alice Chen** (09:00): Morning team!" in inline.text
    assert written.status == 0
    assert "Wrote " in written.text
    assert out.exists() and out.with_suffix(".json").exists()
    doc = json.loads(out.with_suffix(".json").read_text())
    assert doc["reply_count"] == 2
    parsed = json.loads(as_json.text)
    assert parsed["message_count"] == 5
    assert "markdown" in parsed and "json" in parsed


def test_cli_export_write_policy_denial(plugin_module, make_host, tmp_path):
    from hermes_sdk.testing import FakePolicy

    out = tmp_path / "denied" / "general.md"
    json_out = out.with_suffix(".json")
    policy = FakePolicy(denied_writes={str(json_out.resolve())})
    host = make_host(policy=policy)
    with host:
        result = host.run_command("slack export", ["general", "--out", str(out)])
    assert result.status == 1
    assert "Write denied" in result.text
    assert not out.exists()
    assert not json_out.exists()


def test_cli_channels_json_cursor_roundtrip(plugin_module, make_host):
    host = make_host()
    with host:
        first = host.run_command("slack channels", ["--json"])
        page = json.loads(first.text)
        second = host.run_command(
            "slack channels", ["--json", "--cursor", page["next_cursor"]]
        )
    assert json.loads(second.text)["channels"][0]["name"] == "project-falcon"
