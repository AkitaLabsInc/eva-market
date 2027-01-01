"""Offline tool + CLI tests for comms-digest through the SDK TestHost."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from conftest import copy_inbox, inbox_file
from hermes_sdk import CliResult, ToolError
from hermes_sdk.commands import CliCommand
from hermes_sdk.testing import FakePolicy
from hermes_sdk.tools import ArgumentError

TOOL_NAMES = {"digest_build", "digest_sources", "digest_write", "digest_latest"}
CLI_NAMES = {"digest", "digest build", "digest show", "digest sources"}
WINDOW = {"since": "2026-12-30", "until": "2026-12-31"}


def _host_with_inbox(make_host, *, settings=None, policy=None):
    host = make_host(settings=settings, policy=policy)
    copy_inbox(Path(host.services.data_dir) / "inbox")
    return host


# ── declarations ────────────────────────────────────────────────────────────


def test_tools_and_cli_are_declared(plugin_module):
    tools = {tool.name: tool for tool in plugin_module.plugin.tools}
    assert set(tools) == TOOL_NAMES
    assert all(tool.toolset == "digest" for tool in tools.values())
    cli_names = {ext.name for ext in plugin_module.plugin.extensions if isinstance(ext, CliCommand)}
    assert CLI_NAMES <= cli_names
    for model in (
        plugin_module.BuildParams,
        plugin_module.WriteParams,
        plugin_module.LatestParams,
        plugin_module.SourcesParams,
    ):
        assert issubclass(model, plugin_module.ToolParams)
    assert set(tools["digest_build"].schema["parameters"]["properties"]) == {
        "inputs", "inbox", "since", "until", "max_items", "title",
    }
    assert set(tools["digest_write"].schema["parameters"]["properties"]) == {
        "format", "path", "digest", "digest_json", "inputs", "inbox",
        "since", "until", "max_items", "title",
    }
    assert set(tools["digest_sources"].schema["parameters"]["properties"]) == {"inbox", "inputs"}
    assert tools["digest_latest"].schema["parameters"]["properties"] == {}


def test_tools_available_through_host(make_host):
    host = make_host()
    with host:
        for name in sorted(TOOL_NAMES):
            assert host.is_tool_available(name) is True


# ── digest_build / digest_sources / digest_latest ───────────────────────────


def test_digest_build_via_host_reads_default_inbox(make_host):
    host = _host_with_inbox(make_host)
    with host:
        out = host.call_tool("digest_build", WINDOW)
    assert not isinstance(out, ToolError)
    assert set(out) == {"markdown", "json", "sources", "counts", "window"}
    assert out["counts"]["events"] == 20 and out["counts"]["participants"] == 8
    assert out["json"]["schema"] == "eva.comms-digest/1"
    assert out["window"]["label"] == "2026-12-30 00:00 UTC → 2026-12-31 23:59 UTC"
    assert out["markdown"].startswith("# Comms digest")
    assert any(source["parser"] == "slack-export-json" for source in out["sources"])


def test_digest_build_rejects_unknown_argument(make_host):
    host = make_host()
    with host:
        with pytest.raises(ArgumentError):
            host.call_tool("digest_build", {"nope": True})


def test_digest_build_invalid_window_returns_toolerror(make_host):
    host = make_host()
    with host:
        bad = host.call_tool("digest_build", {"since": "nonsense"})
        missing = host.call_tool("digest_build", {"inputs": ["/definitely/missing/file.json"]})
    assert isinstance(bad, ToolError) and bad.details.get("reason") == "invalid_input"
    assert "since must be" in bad.message
    assert isinstance(missing, ToolError) and missing.details.get("reason") == "no_inputs"


def test_digest_sources_via_host_lists_inbox(make_host):
    host = _host_with_inbox(make_host)
    with host:
        out = host.call_tool("digest_sources", {})
    assert isinstance(out, dict) and out["count"] == 14 and out["detected"] == 12
    assert out["exists"] is True and out["inbox"].endswith("inbox")
    entries = {item["file"]: item for item in out["files"]}
    assert entries["teams-general-events.json"]["parser"] == "teams-events-json"
    assert entries["whatsapp-launch-export.json"]["parser"] == "whatsapp-export-json"
    assert entries["unknown.json"]["detected"] is False


def test_digest_sources_with_inputs(make_host):
    host = make_host()
    with host:
        out = host.call_tool("digest_sources", {"inputs": [str(inbox_file("telegram-export.json"))]})
    assert out["count"] == 1 and out["detected"] == 1
    assert out["files"][0]["parser"] == "telegram-events-json"
    assert out["inbox"] is None


def test_digest_latest_before_any_write(make_host):
    host = make_host()
    with host:
        out = host.call_tool("digest_latest", {})
    assert out["found"] is False and "No saved digest" in out["message"]


# ── digest_write / digest_latest ────────────────────────────────────────────


def test_digest_write_markdown_saves_and_latest_reads_back(make_host):
    host = _host_with_inbox(make_host)
    with host:
        built = host.call_tool("digest_build", WINDOW)
        out = host.call_tool("digest_write", {"digest": built, "format": "markdown"})
        assert isinstance(out, dict) and out["written"] is True and out["saved"] is True
        assert out["format"] == "markdown" and out["title"] == "Comms digest"
        assert out["events"] == 20 and out["sources"] == 14
        artifact = Path(out["path"])
        data_dir = Path(host.services.data_dir)
        assert artifact.exists()
        assert artifact.parent == data_dir / "digests" / out["id"]
        assert artifact.name == "digest.md"
        text = artifact.read_text(encoding="utf-8")
        assert text.startswith("# Comms digest")
        assert out["bytes"] == artifact.stat().st_size == len(text.encode("utf-8"))
        assert Path(out["saved_path"]) == data_dir / "digests" / out["id"] / "saved.json"
        assert Path(out["latest_path"]) == data_dir / "digests" / "latest.json"

        latest = host.call_tool("digest_latest", {})
        assert latest["found"] is True
        assert latest["id"] == out["id"] and latest["format"] == "markdown"
        assert latest["title"] == "Comms digest"
        assert latest["path"] == str(artifact)
        assert latest["content"] == text and latest["markdown"] == text
        assert latest["digest"]["schema"] == "eva.comms-digest/1"
        assert latest["digest"]["counts"]["events"] == 20
        assert latest["saved_at"] == "2027-01-01T00:00:00Z" or latest["saved_at"].endswith("Z")
        assert latest["counts"]["events"] == 20
        assert latest["window"]["since_date"] == "2026-12-30"


def test_digest_write_html_to_policy_checked_path(make_host, tmp_path):
    host = _host_with_inbox(make_host)
    target = tmp_path / "briefings" / "weekly-briefing"
    with host:
        out = host.call_tool(
            "digest_write",
            {"inputs": [str(Path(host.services.data_dir) / "inbox")], "format": "html", "path": str(target), **WINDOW},
        )
    assert out["written"] is True and out["format"] == "html"
    expected = target.resolve().with_suffix(".html")
    assert Path(out["path"]) == expected
    html = expected.read_text(encoding="utf-8")
    assert html.startswith("<!DOCTYPE html>")
    assert '<html lang="en">' in html and "<title>Comms digest — Comms Digest</title>" in html
    assert "@media print" in html and "<style>" in html
    assert "<script" not in html.lower()
    assert "Deploy done &amp; verified" in html
    assert "Design Review" in html and "Carry-over" in html
    assert out["bytes"] == expected.stat().st_size


def test_digest_write_text_default_path_under_data_dir(make_host):
    host = _host_with_inbox(make_host)
    with host:
        out = host.call_tool("digest_write", {"format": "text", **WINDOW})
        artifact = Path(out["path"])
        content = artifact.read_text(encoding="utf-8")
        latest = host.call_tool("digest_latest", {})
    assert out["written"] is True and out["format"] == "text"
    assert artifact.name == "digest.txt"
    assert content.startswith("COMMS DIGEST")
    assert "TIMELINE" in content and "\n## " not in content and "**Window:**" not in content
    assert latest["format"] == "text" and latest["content"] == content
    assert latest["markdown"].startswith("# Comms digest")


def test_digest_write_into_existing_directory(make_host, tmp_path):
    folder = tmp_path / "digests-out"
    folder.mkdir()
    host = make_host()
    with host:
        out = host.call_tool(
            "digest_write",
            {"inputs": [str(inbox_file("notes-standup-2026-12-31.md"))], "format": "html", "path": str(folder)},
        )
    assert Path(out["path"]) == folder.resolve() / "digest.html"
    assert Path(out["path"]).is_file()


def test_digest_write_from_digest_json_and_title_override(make_host):
    host = _host_with_inbox(make_host)
    with host:
        built = host.call_tool("digest_build", WINDOW)
        out = host.call_tool(
            "digest_write",
            {"digest_json": json.dumps(built["json"]), "format": "markdown", "title": "Weekly Briefing"},
        )
        written = Path(out["path"]).read_text(encoding="utf-8")
        latest = host.call_tool("digest_latest", {})
    assert out["title"] == "Weekly Briefing"
    assert written.startswith("# Weekly Briefing")
    assert latest["title"] == "Weekly Briefing" and latest["digest"]["title"] == "Weekly Briefing"


def test_digest_write_rejects_mixed_inputs_and_bad_digest(make_host):
    host = _host_with_inbox(make_host)
    with host:
        built = host.call_tool("digest_build", WINDOW)
        both = host.call_tool(
            "digest_write",
            {"digest": built, "inputs": [str(inbox_file("telegram-export.json"))]},
        )
        two = host.call_tool("digest_write", {"digest": built, "digest_json": "{}"})
        bad_schema = host.call_tool("digest_write", {"digest": {"schema": "nope"}})
        bad_json = host.call_tool("digest_write", {"digest_json": "{not-json"})
        not_object = host.call_tool("digest_write", {"digest_json": "[]"})
    assert isinstance(both, ToolError) and both.details.get("reason") == "invalid_input"
    assert isinstance(two, ToolError) and two.details.get("reason") == "invalid_input"
    assert isinstance(bad_schema, ToolError) and bad_schema.details.get("reason") == "invalid_input"
    assert isinstance(bad_json, ToolError) and bad_json.details.get("reason") == "invalid_input"
    assert isinstance(not_object, ToolError) and not_object.details.get("reason") == "invalid_input"
    assert "schema eva.comms-digest/1" in bad_schema.message


def test_digest_write_invalid_format_is_schema_error(make_host):
    host = make_host()
    with host:
        with pytest.raises(ArgumentError):
            host.call_tool("digest_write", {"format": "pdf"})


def test_digest_write_policy_denial_writes_nothing(make_host, tmp_path):
    target = tmp_path / "denied" / "briefing.md"
    policy = FakePolicy(denied_writes={str(target.resolve())})
    host = make_host(policy=policy)
    with host:
        out = host.call_tool(
            "digest_write",
            {"inputs": [str(inbox_file("notes-standup-2026-12-31.md"))], "path": str(target)},
        )
        latest = host.call_tool("digest_latest", {})
        digests_dir = Path(host.services.data_dir) / "digests"
        exists = digests_dir.exists()
    assert isinstance(out, ToolError) and out.details.get("reason") == "write_denied"
    assert "Write denied" in out.message
    assert not target.exists()
    assert latest["found"] is False
    assert exists is False


def test_digest_write_latest_is_most_recent_of_several(make_host):
    host = _host_with_inbox(make_host)
    with host:
        first = host.call_tool("digest_write", {"format": "markdown", **WINDOW})
        second = host.call_tool(
            "digest_write",
            {"inputs": [str(inbox_file("notes-standup-2026-12-31.md"))], "format": "html", "title": "Standup only"},
        )
        latest = host.call_tool("digest_latest", {})
    assert first["id"] != second["id"]
    assert latest["id"] == second["id"] and latest["title"] == "Standup only"
    assert latest["format"] == "html"


# ── CLI ─────────────────────────────────────────────────────────────────────


def test_cli_help_build_and_json(make_host):
    host = _host_with_inbox(make_host)
    with host:
        root = host.run_command("digest", [])
        assert isinstance(root, CliResult) and root.status == 0
        assert "digest build" in root.text and "digest show" in root.text
        built = host.run_command(
            "digest build",
            ["--inbox", str(Path(host.services.data_dir) / "inbox"), "--since", "2026-12-30", "--until", "2026-12-31"],
        )
        assert isinstance(built, CliResult) and built.status == 0
        assert built.text.startswith("# Comms digest") and "## Timeline" in built.text
        as_json = host.run_command(
            "digest build",
            ["--inbox", str(Path(host.services.data_dir) / "inbox"), "--since", "2026-12-30", "--until", "2026-12-31", "--json"],
        )
        assert as_json.status == 0
        payload = json.loads(as_json.text)
        assert payload["schema"] == "eva.comms-digest/1" and payload["counts"]["events"] == 20


def test_cli_build_positional_path_and_repeated_input(make_host):
    host = make_host()
    with host:
        via_positional = host.run_command(
            "digest build",
            [str(inbox_file("notes-standup-2026-12-31.md")), "--since", "2026-12-31", "--until", "2026-12-31", "--json"],
        )
        assert via_positional.status == 0
        doc = json.loads(via_positional.text)
        assert doc["counts"]["events"] == 2
        repeated = host.run_command(
            "digest build",
            [
                "--input", str(inbox_file("notes-standup-2026-12-31.md")),
                "--input", str(inbox_file("telegram-export.json")),
                "--since", "2026-12-31", "--until", "2026-12-31", "--json",
            ],
        )
        assert repeated.status == 0
        # notes-standup contributes 2 events on 2026-12-31; telegram contributes its 07:45 one
        assert json.loads(repeated.text)["counts"]["events"] == 3


def test_cli_build_error_status(make_host):
    host = make_host()
    with host:
        bad = host.run_command("digest build", ["--since", "nonsense"])
        assert isinstance(bad, CliResult) and bad.status == 1
        assert "since must be" in bad.text


def test_cli_show_and_sources(make_host):
    host = _host_with_inbox(make_host)
    with host:
        before = host.run_command("digest show", [])
        assert before.status == 1 and "No saved digest yet" in before.text
        host.call_tool("digest_write", {"format": "markdown", **WINDOW})
        shown = host.run_command("digest show", [])
        assert shown.status == 0 and shown.text.startswith("# Comms digest")
        shown_json = host.run_command("digest show", ["--json"])
        assert shown_json.status == 0
        assert json.loads(shown_json.text)["schema"] == "eva.comms-digest/1"
        sources = host.run_command(
            "digest sources", ["--inbox", str(Path(host.services.data_dir) / "inbox")]
        )
        assert sources.status == 0
        assert "14 file(s), 12 detected" in sources.text
        assert "slack-export-json" in sources.text
        assert "UNRECOGNIZED  unknown.json" in sources.text
        via_input = host.run_command(
            "digest sources", ["--input", str(inbox_file("telegram-export.json"))]
        )
        assert via_input.status == 0 and "telegram-events-json" in via_input.text


def test_cli_sources_missing_inbox(make_host):
    host = make_host()
    with host:
        out = host.run_command("digest sources", [])
    assert out.status == 0 and "No files found" in out.text and "0 file(s), 0 detected" in out.text