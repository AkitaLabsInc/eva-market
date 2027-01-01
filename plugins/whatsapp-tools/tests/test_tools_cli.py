"""Offline tests for the whatsapp_* tools, policy checks and `eva whatsapp` CLI."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from hermes_sdk import ToolError
from hermes_sdk.commands import CliCommand
from hermes_sdk.testing import FakePolicy
from hermes_sdk.tools import ArgumentError

from conftest import fixture_path, fixture_text


def _tools(plugin_module):
    return {tool.name: tool for tool in plugin_module.plugin.tools}


def test_tools_and_cli_are_declared_with_the_whatsapp_toolset(plugin_module):
    tools = _tools(plugin_module)
    assert set(tools) == {"whatsapp_parse", "whatsapp_stats", "whatsapp_export"}
    for tool in tools.values():
        assert tool.toolset == "whatsapp"
    assert tools["whatsapp_parse"].params.__name__ == "ParseParams"
    assert tools["whatsapp_stats"].params.__name__ == "StatsParams"
    assert tools["whatsapp_export"].params.__name__ == "ExportParams"

    cli_names = {
        extension.name
        for extension in plugin_module.plugin.extensions
        if isinstance(extension, CliCommand)
    }
    assert {"whatsapp", "whatsapp parse", "whatsapp stats", "whatsapp export"} <= cli_names


def test_whatsapp_parse_tool_returns_structured_result(make_host):
    android = fixture_path("android_chat.txt")
    with make_host() as host:
        result = host.call_tool("whatsapp_parse", {"path": str(android)})
    assert isinstance(result, dict)
    assert result["path"] == str(android.resolve())
    assert result["file_name"] == "android_chat.txt"
    assert result["format"] == "android"
    assert result["date_order"] == "mdy"
    assert result["message_count"] == 16
    assert result["total_messages"] == 16
    assert result["truncated"] is False
    assert result["participants"] == ["Alice", "Bob", "Carol"]
    assert result["counts"] == {
        "total": 16, "text": 9, "media": 3, "system": 3, "deleted": 1, "edited": 1,
    }
    assert result["messages"][2]["sender"] == "Alice"
    assert result["messages"][2]["text"] == "Hey team, quick sync on the launch plan."
    assert result["messages"][5]["type"] == "media"
    assert result["messages"][6]["media"] == "image"
    assert result["messages"][9]["type"] == "deleted"
    assert result["messages"][9]["edited"] is False
    assert result["messages"][10]["edited"] is True
    assert result["messages"][3]["edited"] is False


def test_whatsapp_parse_tool_fixtures_formats_and_limits(make_host, tmp_path):
    ios = fixture_path("ios_chat.txt")
    eu = fixture_path("ios_eu_24h.txt")
    with make_host() as host:
        ios_result = host.call_tool("whatsapp_parse", {"path": str(ios)})
        eu_result = host.call_tool("whatsapp_parse", {"path": str(eu), "date_order": "dmy"})
        limited = host.call_tool("whatsapp_parse", {"path": str(ios), "max_messages": 5})
    assert ios_result["format"] == "ios"
    assert ios_result["message_count"] == 15
    assert ios_result["messages"][4]["text"] == "First pass attached."
    assert ios_result["messages"][4]["attachments"] == ["00000012-PHOTO-2026-12-31-21-16-50.jpg"]
    assert eu_result["format"] == "ios"
    assert eu_result["date_order"] == "dmy"
    assert eu_result["message_count"] == 4
    assert eu_result["messages"][0]["iso"] == "2026-12-31T21:15:05+00:00"
    assert limited["message_count"] == 5
    assert limited["total_messages"] == 15
    assert limited["truncated"] is True
    assert set(limited["participants"]) == {"Alice", "Bob"}
    assert any("Truncated to the first 5" in warning for warning in limited["warnings"])

    # Settings apply when the call omits the argument (timezone, date_order, max_messages).
    ambiguous = tmp_path / "ambiguous_chat.txt"
    ambiguous.write_text(
        "1/2/27, 10:00 AM - Alice: A\n1/3/27, 10:00 AM - Alice: B\n", encoding="utf-8"
    )
    with make_host(
        settings={"timezone": "America/New_York", "date_order": "dmy", "max_messages": 2}
    ) as host:
        result = host.call_tool("whatsapp_parse", {"path": str(ambiguous)})
    assert result["date_order"] == "dmy"
    assert result["timezone"] == "America/New_York"
    assert result["messages"][0]["date"] == "2027-02-01"
    assert result["messages"][0]["iso"] == "2027-02-01T10:00:00-05:00"
    assert result["message_count"] == 2
    assert result["truncated"] is False

    # timezone setting from a fixture export
    with make_host(settings={"timezone": "America/New_York"}) as host:
        ny = host.call_tool(
            "whatsapp_parse", {"path": str(fixture_path("android_chat.txt")), "max_messages": 1}
        )
    assert ny["messages"][0]["iso"] == "2026-12-31T21:15:00-05:00"


def test_whatsapp_parse_tool_errors_and_schema_validation(make_host, tmp_path):
    android = fixture_path("android_chat.txt")
    bad = tmp_path / "not_a_chat.txt"
    bad.write_text("just some text\nno headers\n", encoding="utf-8")

    with make_host() as host:
        missing = host.call_tool("whatsapp_parse", {"path": str(tmp_path / "nope.txt")})
        unparseable = host.call_tool("whatsapp_parse", {"path": str(bad)})
        no_path = host.call_tool("whatsapp_parse", {"path": ""})
        with pytest.raises(ArgumentError):
            host.call_tool("whatsapp_parse", {"path": str(android), "bogus": 1})
        with pytest.raises(ArgumentError):
            host.call_tool("whatsapp_parse", {"path": str(android), "max_messages": 0})
        with pytest.raises(ArgumentError):
            host.call_tool("whatsapp_parse", {"path": str(android), "format": "email"})
    assert isinstance(missing, ToolError)
    assert missing.details["reason"] == "read_failed"
    assert "File not found" in missing.message
    assert isinstance(unparseable, ToolError)
    assert unparseable.details["reason"] == "unparseable"
    assert isinstance(no_path, ToolError)
    assert no_path.details["reason"] == "invalid_arguments"

    denied_path = str(android.resolve())
    policy = FakePolicy(denied_reads={denied_path})
    with make_host(policy=policy) as host:
        denied = host.call_tool("whatsapp_parse", {"path": str(android)})
        stats_denied = host.call_tool("whatsapp_stats", {"path": str(android)})
    assert isinstance(denied, ToolError)
    assert denied.details["reason"] == "read_denied"
    assert "Read denied" in denied.message
    assert isinstance(stats_denied, ToolError)
    assert stats_denied.details["reason"] == "read_denied"


def test_whatsapp_stats_tool(make_host):
    android = fixture_path("android_chat.txt")
    with make_host() as host:
        result = host.call_tool("whatsapp_stats", {"path": str(android)})
        limited = host.call_tool("whatsapp_stats", {"path": str(android), "max_messages": 5})
    assert isinstance(result, dict)
    assert result["path"] == str(android.resolve())
    assert result["format"] == "android"
    assert result["authored_count"] == 13
    assert result["day_count"] == 2
    rows = {row["name"]: row for row in result["per_participant"]}
    assert rows["Alice"]["messages"] == 6
    assert rows["Bob"]["messages"] == 5
    assert rows["Carol"]["deleted"] == 1
    assert result["busiest_hours"] == [
        {"hour": 21, "messages": 10},
        {"hour": 8, "messages": 2},
        {"hour": 23, "messages": 1},
    ]
    assert result["busiest_day"] == {"date": "2026-12-31", "messages": 11}
    assert result["media"]["total"] == 3
    assert result["per_day"][0]["weekday"] == "Thursday"
    assert len(result["by_hour"]) == 24

    assert limited["message_count"] == 5
    assert limited["total_messages"] == 16
    assert limited["truncated"] is True
    assert limited["authored_count"] == 3
    assert {row["name"] for row in limited["per_participant"]} == {"Alice", "Bob"}


def test_whatsapp_export_tool_inline(make_host):
    android = fixture_path("android_chat.txt")
    with make_host() as host:
        result = host.call_tool("whatsapp_export", {"path": str(android)})
        windowed = host.call_tool(
            "whatsapp_export",
            {"path": str(android), "since": "2027-01-01", "until": "2027-01-01"},
        )
        blank_out = host.call_tool("whatsapp_export", {"path": str(android), "out": "   "})

    assert result["written"] is False
    assert result["schema"] == "eva.whatsapp-export/1"
    assert result["message_count"] == 16
    assert result["authored_count"] == 13
    assert result["system_count"] == 3
    assert result["day_count"] == 2
    assert result["matched_count"] == 16
    assert result["truncated"] is False
    assert result["source"]["format"] == "android"
    assert result["json"]["schema"] == "eva.whatsapp-export/1"
    assert result["json"]["message_count"] == 16
    assert len(result["json"]["events"]) == 16
    assert len(result["json"]["days"]) == 2
    assert result["json"]["generated_at"].endswith("Z")
    assert result["markdown"].startswith("# WhatsApp export — android_chat.txt")
    assert "## 2026-12-31 (Thursday)" in result["markdown"]
    assert "**Alice** (21:16): Hey team, quick sync on the launch plan." in result["markdown"]
    assert "Messages and calls are end-to-end encrypted" not in result["markdown"]
    assert "**Carol** (21:22): [deleted message]" in result["markdown"]

    assert windowed["message_count"] == 3
    assert windowed["authored_count"] == 2
    assert windowed["system_count"] == 1
    assert windowed["day_count"] == 1
    assert windowed["window"]["since"] == "2027-01-01"
    assert windowed["window"]["until"] == "2027-01-01"
    assert "## 2027-01-01 (Friday)" in windowed["markdown"]
    assert "## 2026-12-31" not in windowed["markdown"]
    assert blank_out["written"] is False

    with make_host() as host:
        invalid = host.call_tool("whatsapp_export", {"path": str(android), "since": "2027-1-1"})
        reversed_window = host.call_tool(
            "whatsapp_export",
            {"path": str(android), "since": "2027-01-02", "until": "2027-01-01"},
        )
    assert isinstance(invalid, ToolError)
    assert invalid.details["reason"] == "invalid_date"
    assert isinstance(reversed_window, ToolError)
    assert reversed_window.details["reason"] == "invalid_arguments"


def test_whatsapp_export_tool_writes_relative_paths_under_data_dir(make_host):
    android = fixture_path("android_chat.txt")
    with make_host() as host:
        result = host.call_tool(
            "whatsapp_export", {"path": str(android), "out": "exports/launch"}
        )
        data_dir = Path(host.services.data_dir)
        md_path = data_dir / "exports" / "launch.md"
        json_path = data_dir / "exports" / "launch.json"
        assert result["written"] is True
        assert result["path"] == str(md_path.resolve())
        assert result["json_path"] == str(json_path.resolve())
        assert result["markdown_bytes"] == md_path.stat().st_size
        assert result["json_bytes"] == json_path.stat().st_size
        assert result["files"] == [
            {"format": "markdown", "path": str(md_path.resolve()), "bytes": result["markdown_bytes"]},
            {"format": "json", "path": str(json_path.resolve()), "bytes": result["json_bytes"]},
        ]
        assert "markdown" not in result
        assert result["message_count"] == 16
        assert result["day_count"] == 2
        markdown = md_path.read_text(encoding="utf-8")
        document = json.loads(json_path.read_text(encoding="utf-8"))
        assert markdown.startswith("# WhatsApp export — android_chat.txt")
        assert "**Alice** (21:16): Hey team, quick sync on the launch plan." in markdown
        assert document["schema"] == "eva.whatsapp-export/1"
        assert document["events"][0]["type"] == "system"
        assert len(document["days"]) == 2


def test_whatsapp_export_tool_out_suffix_pairing_and_absolute_path(make_host, tmp_path):
    android = fixture_path("android_chat.txt")
    with make_host() as host:
        json_out = host.call_tool(
            "whatsapp_export", {"path": str(android), "out": "out/chat.json"}
        )
        md_out = host.call_tool(
            "whatsapp_export", {"path": str(android), "out": "out/notes.md"}
        )
        absolute = host.call_tool(
            "whatsapp_export",
            {"path": str(android), "out": str(tmp_path / "abs" / "chat")},
        )
        data_dir = Path(host.services.data_dir)
        assert json_out["json_path"] == str((data_dir / "out" / "chat.json").resolve())
        assert json_out["path"] == str((data_dir / "out" / "chat.md").resolve())
        assert (data_dir / "out" / "chat.json").is_file()
        assert (data_dir / "out" / "chat.md").is_file()
        assert md_out["path"] == str((data_dir / "out" / "notes.md").resolve())
        assert md_out["json_path"] == str((data_dir / "out" / "notes.json").resolve())
        assert (data_dir / "out" / "notes.json").is_file()
        assert absolute["path"] == str((tmp_path / "abs" / "chat.md").resolve())
        assert absolute["json_path"] == str((tmp_path / "abs" / "chat.json").resolve())
        assert (tmp_path / "abs" / "chat.md").is_file()
        assert (tmp_path / "abs" / "chat.json").is_file()


def test_whatsapp_export_write_policy_denial_writes_nothing(make_host, tmp_path):
    android = fixture_path("android_chat.txt")
    md_target = (tmp_path / "blocked" / "chat.md").resolve()
    json_target = (tmp_path / "blocked" / "chat.json").resolve()

    policy = FakePolicy(denied_writes={str(md_target)})
    with make_host(policy=policy) as host:
        denied_md = host.call_tool(
            "whatsapp_export", {"path": str(android), "out": str(md_target)}
        )
    assert isinstance(denied_md, ToolError)
    assert denied_md.details["reason"] == "write_denied"
    assert "Write denied" in denied_md.message
    assert not md_target.exists()
    assert not json_target.exists()

    policy = FakePolicy(denied_writes={str(json_target)})
    with make_host(policy=policy) as host:
        denied_json = host.call_tool(
            "whatsapp_export", {"path": str(android), "out": str(md_target)}
        )
    assert isinstance(denied_json, ToolError)
    assert denied_json.details["reason"] == "write_denied"
    assert not md_target.exists()
    assert not json_target.exists()


def test_cli_parse_and_stats(make_host):
    android = fixture_path("android_chat.txt")
    with make_host() as host:
        help_result = host.run_command("whatsapp", [])
        parsed = host.run_command("whatsapp parse", [str(android)])
        parsed_json = host.run_command("whatsapp parse", [str(android), "--json"])
        limited = host.run_command("whatsapp parse", [str(android), "--max-messages", "5"])
        stats_result = host.run_command("whatsapp stats", [str(android)])
        stats_json = host.run_command("whatsapp stats", [str(android), "--json"])

    assert help_result.status == 0
    assert "Usage: eva whatsapp" in help_result.text
    assert "whatsapp_export" in help_result.text

    assert parsed.status == 0
    assert "Format: Android export (date order mdy, timezone UTC)" in parsed.text
    assert "Messages: 16 (13 authored: text 9, media 3, deleted 1; 3 system; 1 edited)" in parsed.text
    assert "Participants: Alice (6), Bob (5), Carol (2)" in parsed.text
    assert "Date range: 2026-12-31T21:15:00+00:00 → 2027-01-01T08:07:00+00:00" in parsed.text

    doc = json.loads(parsed_json.text)
    assert parsed_json.status == 0
    assert doc["format"] == "android"
    assert doc["message_count"] == 16
    assert len(doc["messages"]) == 16

    assert limited.status == 0
    assert "truncated from 16" in limited.text

    assert stats_result.status == 0
    assert "Participants:" in stats_result.text
    assert "Alice" in stats_result.text
    assert "46.2%" in stats_result.text
    assert "Busiest hours: 21:00 (10), 08:00 (2), 23:00 (1)" in stats_result.text
    assert "Busiest day: 2026-12-31 (11)" in stats_result.text
    assert "Media: 3 — image 2, media 1" in stats_result.text
    assert "2026-12-31 (Thursday): 11 authored, 2 system" in stats_result.text

    stats_doc = json.loads(stats_json.text)
    assert stats_json.status == 0
    assert stats_doc["day_count"] == 2
    assert len(stats_doc["by_hour"]) == 24


def test_cli_export_inline_window_and_file_output(make_host):
    android = fixture_path("android_chat.txt")
    with make_host() as host:
        default = host.run_command("whatsapp export", [str(android)])
        windowed = host.run_command("whatsapp export", [str(android), "--since", "2027-01-01"])
        as_json = host.run_command("whatsapp export", [str(android), "--json"])
        written = host.run_command("whatsapp export", [str(android), "--out", "cli/launch"])
        data_dir = Path(host.services.data_dir)
        assert default.status == 0
        assert default.text.startswith("# WhatsApp export — android_chat.txt")
        assert "## 2026-12-31 (Thursday)" in default.text
        assert "## 2027-01-01 (Friday)" in default.text
        assert "**Alice** (21:16): Hey team, quick sync on the launch plan." in default.text

        assert windowed.status == 0
        assert "## 2027-01-01 (Friday)" in windowed.text
        assert "## 2026-12-31" not in windowed.text

        json_doc = json.loads(as_json.text)
        assert as_json.status == 0
        assert json_doc["schema"] == "eva.whatsapp-export/1"
        assert json_doc["message_count"] == 16

        assert written.status == 0
        assert "Wrote Markdown:" in written.text
        assert "Wrote JSON:" in written.text
        assert (data_dir / "cli" / "launch.md").is_file()
        assert (data_dir / "cli" / "launch.json").is_file()
        assert str((data_dir / "cli" / "launch.md").resolve()) in written.text


def test_cli_errors_return_status_one(make_host, tmp_path):
    with make_host() as host:
        missing = host.run_command("whatsapp parse", [str(tmp_path / "nope.txt")])
        bad_export = host.run_command(
            "whatsapp export",
            [str(fixture_path("android_chat.txt")), "--since", "2027-01-02", "--until", "2027-01-01"],
        )
    assert missing.status == 1
    assert "File not found" in missing.text
    assert bad_export.status == 1
    assert "since must not be after until" in bad_export.text