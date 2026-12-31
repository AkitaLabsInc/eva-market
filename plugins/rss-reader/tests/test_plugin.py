"""SDK declarations, slash parsing, tool behaviour and command bridge."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from hermes_sdk import OAuthStatus, ToolError
from hermes_sdk.testing import FakeServices, TestHost
from hermes_sdk.tools import ArgumentError


def _host(module, tmp_path, **kwargs):
    services = FakeServices(profile_home=tmp_path, profile="default", **kwargs)
    return TestHost(module.plugin, services=services, plugin_id="rss-reader")


def test_declares_tool_command_and_blueprint(plugin_module):
    names = [tool.name for tool in plugin_module.plugin.tools]
    assert names == ["rss_reader"]
    tool = plugin_module.plugin.tools[0]
    assert tool.toolset == "rss-reader"
    assert tool.emoji == "📰"
    extensions = {ext.name: ext for ext in plugin_module.plugin.extensions}
    assert "rss" in extensions
    assert extensions["rss"].argument_mode == "mixed"
    blueprints = {bp.key: bp for bp in plugin_module.plugin.blueprints}
    assert "daily-digest" in blueprints
    blueprint = blueprints["daily-digest"]
    assert [slot.name for slot in blueprint.slots] == [
        "time",
        "recurrence",
        "scope",
        "feed",
        "deliver",
    ]
    assert "rss_reader" in blueprint.prompt_template
    assert "Register Eva Tools" in blueprint.prompt_template


def test_refresh_forms(plugin_module):
    assert plugin_module._parse("refresh") == ("refresh", {})
    assert plugin_module._parse("refresh 30m") == ("refresh-period", {"minutes": 30})


def test_refine_defaults_and_bounds(plugin_module):
    assert plugin_module._parse("refine") == ("refine", {"days": 30})
    assert plugin_module._parse("refine 14d") == ("refine", {"days": 14})
    assert plugin_module._parse("refine starred") == ("refine-starred", {})
    assert plugin_module._parse("refine stars") == ("refine-starred", {})
    with pytest.raises(ValueError):
        plugin_module._parse("refine 366d")


def test_mute_and_add_scope(plugin_module):
    assert plugin_module._parse("mute model spam") == (
        "add-filter",
        {"kind": "keyword", "phrase": "model spam"},
    )
    assert plugin_module._parse("mute tag important") == (
        "add-filter",
        {"kind": "tag", "tag": "important"},
    )
    assert plugin_module._parse("add example.com, Example to Research") == (
        "add",
        {"source": "example.com, Example", "folder": "Research"},
    )
    assert plugin_module._parse("add example.com") == (
        "add",
        {"source": "example.com", "folder": ""},
    )


def test_mark_read_digest_and_health_forms(plugin_module):
    assert plugin_module._parse("mark-read all") == ("mark-read", {"scope": "all"})
    assert plugin_module._parse("mark-read folder Research") == (
        "mark-read",
        {"scope": "folder", "target": "Research"},
    )
    assert plugin_module._parse("mark-read feed Daily News") == (
        "mark-read",
        {"scope": "feed", "target": "Daily News"},
    )
    assert plugin_module._parse("digest unread 7d") == (
        "digest",
        {"scope": "unread", "days": 7},
    )
    assert plugin_module._parse("digest unread") == (
        "digest",
        {"scope": "unread", "days": None},
    )
    assert plugin_module._parse("digest saved") == ("digest", {"scope": "saved"})
    assert plugin_module._parse("health") == ("health", {})
    assert plugin_module._parse("digest-post") == ("digest-post", {"scope": "unread"})
    assert plugin_module._parse("find paizo") == ("find", {"query": "paizo"})
    with pytest.raises(ValueError):
        plugin_module._parse("mark-read")
    with pytest.raises(ValueError):
        plugin_module._parse("digest unread 366d")
    with pytest.raises(ValueError):
        plugin_module._parse("health now")
    with pytest.raises(ValueError):
        plugin_module._parse("bogus")


def test_slash_refresh_emits_sdk_command_event(plugin_module, tmp_path):
    host = _host(plugin_module, tmp_path)
    with host:
        message = host.run_command("rss", ["refresh", "30m"])
        assert "30 minutes" in message
        emitted = host.services.events.emitted
        assert len(emitted) == 1
        event, payload = emitted[0]
        assert event == "command"
        assert payload["action"] == "refresh-period"
        assert payload["payload"] == {"minutes": 30}
        assert payload["reply"] is False
        assert payload["id"]
        assert plugin_module._LAST_EVENT["event"] == "plugin.rss-reader.command"
        assert plugin_module._LAST_EVENT["payload"]["action"] == "refresh-period"


def test_tool_is_unavailable_and_errors_when_tools_are_off(plugin_module, tmp_path):
    host = _host(plugin_module, tmp_path)
    with host:
        assert host.is_tool_available("rss_reader") is False
        out = host.call_tool("rss_reader", {"action": "list_feeds"})
        assert isinstance(out, ToolError)
        assert "RSS tools are off" in out.message
        assert "Register Eva Tools" in out.message


def test_tool_rejects_unknown_action_and_extra_fields_ignored(plugin_module, tmp_path):
    host = _host(plugin_module, tmp_path)
    with host:
        with pytest.raises(ArgumentError):
            host.call_tool("rss_reader", {"action": "nope"})
        out = host.call_tool("rss_reader", {"action": "list_feeds", "extra": 1})
        assert isinstance(out, ToolError)  # tools still off; extra key was ignored


def test_tool_enqueues_and_reads_result(plugin_module, tmp_path, monkeypatch):
    host = _host(plugin_module, tmp_path)
    monkeypatch.setattr(plugin_module._tools.uuid, "uuid4", lambda: "tool-cmd-1")
    with host:
        data = Path(host.services.data_dir)
        data.mkdir(parents=True, exist_ok=True)
        (data / "tools-enabled.json").write_text('{"enabled": true}', encoding="utf-8")
        results = data / "results"
        results.mkdir(parents=True, exist_ok=True)
        (results / "tool-cmd-1.json").write_text(
            json.dumps({"id": "tool-cmd-1", "ok": True, "result": [{"title": "One"}]}),
            encoding="utf-8",
        )
        assert host.is_tool_available("rss_reader") is True
        out = host.call_tool("rss_reader", {"action": "list_feeds"})
        assert isinstance(out, str)
        assert "One" in out
        assert not (results / "tool-cmd-1.json").exists()
        emitted = host.services.events.emitted
        assert emitted and emitted[0][0] == "command"
        assert emitted[0][1]["action"] == "list-feeds"
        assert emitted[0][1]["reply"] is True


def test_tool_maps_actions_and_errors(plugin_module, tmp_path, monkeypatch):
    host = _host(plugin_module, tmp_path)
    monkeypatch.setattr(plugin_module._tools.uuid, "uuid4", lambda: "tool-cmd-2")
    with host:
        data = Path(host.services.data_dir)
        data.mkdir(parents=True, exist_ok=True)
        (data / "tools-enabled.json").write_text('{"enabled": true}', encoding="utf-8")
        results = data / "results"
        results.mkdir(parents=True, exist_ok=True)
        (results / "tool-cmd-2.json").write_text(
            json.dumps({"id": "tool-cmd-2", "ok": True, "result": "starred"}),
            encoding="utf-8",
        )
        out = host.call_tool("rss_reader", {"action": "star", "id": "a1", "saved": False})
        assert out == "starred"
        record = host.services.events.emitted[-1][1]
        assert record["action"] == "star"
        assert record["payload"] == {"id": "a1", "title": "", "url": "", "saved": False}
        # Missing required phrase becomes a ToolError, not an exception.
        missing = host.call_tool("rss_reader", {"action": "find"})
        assert isinstance(missing, ToolError)
        assert "search phrase" in missing.message


def test_tool_formats_failed_command_result_as_tool_error(plugin_module, tmp_path, monkeypatch):
    host = _host(plugin_module, tmp_path)
    monkeypatch.setattr(plugin_module._tools.uuid, "uuid4", lambda: "tool-cmd-3")
    with host:
        data = Path(host.services.data_dir)
        data.mkdir(parents=True, exist_ok=True)
        (data / "tools-enabled.json").write_text('{"enabled": true}', encoding="utf-8")
        results = data / "results"
        results.mkdir(parents=True, exist_ok=True)
        (results / "tool-cmd-3.json").write_text(
            json.dumps({"id": "tool-cmd-3", "ok": False, "error": "desktop exploded"}),
            encoding="utf-8",
        )
        out = host.call_tool("rss_reader", {"action": "health"})
        assert isinstance(out, ToolError)
        assert "desktop exploded" in out.message


def test_slash_find_formats_article_matches(plugin_module, tmp_path, monkeypatch):
    host = _host(plugin_module, tmp_path)
    monkeypatch.setattr(plugin_module._tools.uuid, "uuid4", lambda: "find-cmd-1")
    with host:
        data = Path(host.services.data_dir)
        data.mkdir(parents=True, exist_ok=True)
        results = data / "results"
        results.mkdir(parents=True, exist_ok=True)
        (results / "find-cmd-1.json").write_text(
            json.dumps(
                {
                    "id": "find-cmd-1",
                    "ok": True,
                    "result": {
                        "query": "paizo",
                        "count": 1,
                        "articles": [
                            {
                                "title": "Pathfinder news",
                                "feed": "RPG Daily",
                                "url": "https://example.com/p",
                                "body": "A body",
                            }
                        ],
                        "more_titles": [{"title": "More", "feed": "Other"}],
                    },
                }
            ),
            encoding="utf-8",
        )
        out = host.run_command("rss", "find paizo")
        assert "1 title match for paizo" in out
        assert "## Pathfinder news (RPG Daily)" in out
        assert "more title matches" in out
        assert host.services.events.emitted[0][1]["action"] == "find"
        assert host.services.events.emitted[0][1]["reply"] is True


def test_digest_post_returns_rendered_text_without_chat_origin(plugin_module, tmp_path, monkeypatch):
    host = _host(plugin_module, tmp_path)
    monkeypatch.setattr(plugin_module._tools.uuid, "uuid4", lambda: "digest-cmd-1")
    with host:
        data = Path(host.services.data_dir)
        data.mkdir(parents=True, exist_ok=True)
        (data / "tools-enabled.json").write_text('{"enabled": true}', encoding="utf-8")
        results = data / "results"
        results.mkdir(parents=True, exist_ok=True)
        (results / "digest-cmd-1.json").write_text(
            json.dumps(
                {
                    "id": "digest-cmd-1",
                    "ok": True,
                    "result": {
                        "articles": [
                            {
                                "title": "Story",
                                "feed": "Feed",
                                "url": "https://example.com/story",
                                "grade": "important",
                            }
                        ]
                    },
                }
            ),
            encoding="utf-8",
        )
        out = host.run_command("rss", "digest-post unread")
        assert "RSS digest (unread, 1 article)" in out
        assert "- Story [important] (Feed)" in out
        assert "https://example.com/story" in out


def test_digest_post_posts_to_gateway_chat_origin(plugin_module, tmp_path, monkeypatch):
    from hermes_sdk import SessionOrigin
    from hermes_sdk.testing import FakeSession

    session = FakeSession(
        "s1",
        origin=SessionOrigin(platform="telegram", chat_id="42", user_id="u1"),
        key="telegram:42",
    )
    host = _host(plugin_module, tmp_path, session=session)
    monkeypatch.setattr(plugin_module._tools.uuid, "uuid4", lambda: "digest-cmd-2")
    with host:
        data = Path(host.services.data_dir)
        data.mkdir(parents=True, exist_ok=True)
        (data / "tools-enabled.json").write_text('{"enabled": true}', encoding="utf-8")
        results = data / "results"
        results.mkdir(parents=True, exist_ok=True)
        (results / "digest-cmd-2.json").write_text(
            json.dumps(
                {
                    "id": "digest-cmd-2",
                    "ok": True,
                    "result": {
                        "articles": [
                            {"title": "One", "feed": "Feed", "url": "https://example.com/1"},
                            {"title": "Two", "feed": "Feed", "url": "https://example.com/2"},
                        ]
                    },
                }
            ),
            encoding="utf-8",
        )
        out = host.run_command("rss", "digest-post unread")
        assert out == "RSS digest posted to telegram (2 articles)."
        assert len(host.services.session.posts) == 1
        posted = next(iter(host.services.session.posts.values()))
        assert "RSS digest (unread, 2 articles)" in posted


def test_tools_off_digest_post_returns_explanation(plugin_module, tmp_path):
    host = _host(plugin_module, tmp_path)
    with host:
        out = host.run_command("rss", "digest-post")
        assert "RSS tools are off" in out


def test_help_and_invalid_command(plugin_module, tmp_path):
    host = _host(plugin_module, tmp_path)
    with host:
        assert "Usage: /rss refresh" in host.run_command("rss", "help")
        assert "Refresh period must be" in host.run_command("rss", "refresh 7m")


def test_no_shell_or_linux_only_assumptions(plugin_module):
    root = Path(__file__).resolve().parents[1]
    python_files = list(root.glob("*.py")) + [root / "dashboard" / "plugin_api.py"]
    for path in python_files:
        text = path.read_text(encoding="utf-8")
        for forbidden in ("subprocess", "os.system", "shell=True", '"/proc', "'/proc", "platform.system("):
            assert forbidden not in text, f"{path.name} mentions {forbidden}"
    js = (root / "desktop" / "plugin.js").read_text(encoding="utf-8")
    for forbidden in ("powershell", "shell.exec", "process.platform", "child_process"):
        assert forbidden not in js, f"plugin.js mentions {forbidden}"
