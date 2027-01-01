"""Offline tests for mrkdwn→Markdown conversion and channel export (Markdown + JSON)."""

from __future__ import annotations

import json

import pytest
from conftest import (
    PAGE2_HISTORY,
    T1,
    T1_REPLY,
    T1_REPLY2,
    T2,
    T3,
    T4,
    T5,
    fixture_json,
    json_response,
    slack_http,
    submodule,
)
from hermes_sdk.testing import FakePolicy


# ── mrkdwn → Markdown conversion ────────────────────────────────────────────


def test_markdown_converts_bold_links_and_entities(plugin_module):
    export_mod = submodule("export")
    text = "Morning *team*! Full doc: <https://example.com/launch|Launch doc> &amp; notes below."
    assert (
        export_mod.slack_to_markdown(text, {})
        == "Morning **team**! Full doc: [Launch doc](https://example.com/launch) & notes below."
    )


def test_markdown_converts_mentions_and_channel_references(plugin_module):
    export_mod = submodule("export")
    users = {"U061F7AUR": "Alice Chen", "U012A3CDE": "Egon Spengler"}
    text = (
        "I'll own the <#C0FALCON99|project-falcon> checklist. cc <@U012A3CDE> "
        "and <@U0UNKNOWN1|alice> <!here> <!channel>"
    )
    assert (
        export_mod.slack_to_markdown(text, users)
        == "I'll own the #project-falcon checklist. cc @Egon Spengler and @alice @here @channel"
    )


def test_markdown_link_variants(plugin_module):
    export_mod = submodule("export")
    assert export_mod.slack_to_markdown("<https://example.com>") == "https://example.com"
    assert (
        export_mod.slack_to_markdown("<mailto:alice@example.com|alice@example.com>")
        == "[alice@example.com](mailto:alice@example.com)"
    )
    assert export_mod.slack_to_markdown("<mailto:alice@example.com>") == "alice@example.com"
    assert (
        export_mod.slack_to_markdown("<https://example.com/a?x=1&amp;y=2|Docs &amp; more>")
        == "[Docs & more](https://example.com/a?x=1&y=2)"
    )
    # an unknown angle-bracket token is preserved rather than swallowed
    assert export_mod.slack_to_markdown("see <weird_thing>") == "see <weird_thing>"


def test_markdown_protects_code_spans_and_fences(plugin_module):
    export_mod = submodule("export")
    source = 'Run `*not bold*` and:\n```python\nx = "*also not bold*"\n```'
    converted = export_mod.slack_to_markdown(source)
    assert "`*not bold*`" in converted
    assert '*also not bold*' in converted
    assert "**not bold**" not in converted
    assert "**also not bold**" not in converted


def test_markdown_normalizes_single_line_fence(plugin_module):
    export_mod = submodule("export")
    assert export_mod.slack_to_markdown("```print('hi')```") == "```\nprint('hi')\n```"


def test_markdown_strike_bullets_blockquote_and_plain_markdown(plugin_module):
    export_mod = submodule("export")
    assert (
        export_mod.slack_to_markdown("~old~ plan\n• first item\n• second item")
        == "~~old~~ plan\n- first item\n- second item"
    )
    assert export_mod.slack_to_markdown("&gt; quoted &amp; true") == "> quoted & true"
    assert export_mod.slack_to_markdown("_before_ Friday") == "_before_ Friday"
    assert export_mod.slack_to_markdown("2 * 3 * 4") == "2 * 3 * 4"
    assert export_mod.slack_to_markdown("**already bold**") == "**already bold**"
    assert export_mod.slack_to_markdown(None) == ""


# ── export: inline Markdown + JSON ──────────────────────────────────────────


def test_export_inline_over_window_by_name(make_service):
    service, http, _, _ = make_service()
    result = service.export("general", oldest="2026-12-01", latest="2026-12-02")
    assert result["channel"] == {"id": "C012AB3CD", "name": "general", "is_private": False}
    assert result["message_count"] == 5
    assert result["top_level_count"] == 5
    assert result["reply_count"] == 0
    assert result["day_count"] == 2
    assert result["days"] == [
        {"date": "2026-12-01", "weekday": "Tuesday", "message_count": 3},
        {"date": "2026-12-02", "weekday": "Wednesday", "message_count": 2},
    ]
    assert result["truncated"] is False
    assert result["warnings"] == []
    assert result["timezone"] == "UTC"
    assert result["window"] == {
        "oldest": "2026-12-01T00:00:00Z",
        "latest": "2026-12-02T23:59:59Z",
        "oldest_ts": "1796083200.000000",
        "latest_ts": "1796255999.999999",
    }

    doc = result["json"]
    assert doc["schema"] == "eva.slack-export/1"
    assert doc["generated_at"] == "2026-12-31T21:00:00Z"
    assert doc["channel"] == {
        "id": "C012AB3CD",
        "name": "general",
        "is_private": False,
        "topic": "Company-wide announcements and work-based matters",
        "purpose": "This channel is for team-wide communication and announcements.",
        "member_count": 12,
    }
    day1, day2 = doc["days"]
    assert day1["date"] == "2026-12-01" and day1["weekday"] == "Tuesday"
    assert [m["ts"] for m in day1["messages"]] == [T1, T2, T3]
    assert [m["user_name"] for m in day1["messages"]] == ["Alice Chen", "Bob Smith", "Egon Spengler"]
    assert [m["time"] for m in day1["messages"]] == ["09:00", "09:05", "09:10"]
    assert [m["date"] for m in day1["messages"]] == ["2026-12-01", "2026-12-01", "2026-12-01"]
    first = day1["messages"][0]
    assert first["datetime"] == "2026-12-01T09:00:00Z"
    assert first["is_thread_parent"] is True and first["reply_count"] == 2
    assert (
        first["markdown"]
        == "Morning team! Quick sync on the **launch** checklist. Full doc: "
        "[Launch doc](https://example.com/launch) & notes below."
    )
    assert (
        day1["messages"][1]["markdown"]
        == "I'll own the #project-falcon checklist. cc @Egon Spengler"
    )
    assert (
        day1["messages"][2]["markdown"]
        == 'Snippet:\n```\nprint("ready")\n```\n> Reminder: review _before_ Friday & flag risks.'
    )
    assert [m["ts"] for m in day2["messages"]] == [T4, T5]
    assert day2["messages"][0]["user_name"] == "Alice Chen"
    assert day2["messages"][1]["subtype"] == "channel_join"
    assert day2["messages"][1]["user_name"] == "U0NEW00001"

    markdown = result["markdown"]
    assert markdown.startswith("# #general — Slack export")
    assert "- **Channel:** #general (`C012AB3CD`, public)" in markdown
    assert "- **Topic:** Company-wide announcements and work-based matters" in markdown
    assert "- **Window:** 2026-12-01 00:00 UTC → 2026-12-02 23:59 UTC" in markdown
    assert "- **Messages:** 5 (5 top-level, 0 thread replies)" in markdown
    assert "- **Timezone:** UTC" in markdown
    assert "- **Exported:** 2026-12-31T21:00:00Z" in markdown
    assert "## 2026-12-01 (Tuesday)" in markdown
    assert "## 2026-12-02 (Wednesday)" in markdown
    assert (
        "**Alice Chen** (09:00): Morning team! Quick sync on the **launch** checklist."
        in markdown
    )
    assert "**Bob Smith** (09:05): I'll own the #project-falcon checklist. cc @Egon Spengler" in markdown
    assert "**Egon Spengler** (09:10): Snippet:" in markdown
    assert '```\nprint("ready")\n```' in markdown
    assert "> Reminder: review _before_ Friday & flag risks." in markdown
    assert "**Alice Chen** (10:30): Day two update: three items open, one blocker (vendor contract)." in markdown
    assert "**U0NEW00001** (10:40): @U0NEW00001 has joined the channel" in markdown

    calls = http.calls("conversations.history")
    assert len(calls) == 2
    assert calls[0]["params"] == {
        "channel": "C012AB3CD",
        "oldest": "1796083200.000000",
        "latest": "1796255999.999999",
        "inclusive": "true",
        "limit": "200",
    }
    assert calls[1]["params"]["cursor"] == PAGE2_HISTORY


def test_export_timezone_groups_days_in_configured_timezone(make_service):
    http = slack_http(
        **{
            "conversations.history": lambda params, body: json_response(
                fixture_json("conversations_history_night.json")
            )
        }
    )
    service, _, _, _ = make_service(http=http, settings={"timezone": "America/New_York"})
    result = service.export("C012AB3CD")
    assert result["timezone"] == "America/New_York"
    assert result["day_count"] == 1
    assert result["days"] == [
        {"date": "2026-12-01", "weekday": "Tuesday", "message_count": 1}
    ]
    message = result["json"]["days"][0]["messages"][0]
    assert message["datetime"] == "2026-12-02T01:30:00Z"
    assert message["date"] == "2026-12-01"
    assert message["time"] == "20:30"
    assert "## 2026-12-01 (Tuesday)" in result["markdown"]
    assert "**Alice Chen** (20:30): Late-night deploy check-in: all quiet." in result["markdown"]
    assert "- **Window:** most recent messages" in result["markdown"]


def test_export_max_messages_cap_and_truncation(make_service):
    service, http, _, _ = make_service(settings={"max_export_messages": 2})
    result = service.export("general", max_messages=10)
    assert result["message_count"] == 2
    assert result["top_level_count"] == 2
    assert result["truncated"] is True
    assert [m["ts"] for m in result["json"]["days"][0]["messages"]] == [T4, T5]
    assert "- **Truncated:** yes" in result["markdown"]
    assert http.calls("conversations.history")[0]["params"]["limit"] == "2"


def test_export_include_replies_nests_and_quotes_thread_replies(make_service):
    service, http, _, _ = make_service()
    result = service.export("general", include_replies=True)
    assert result["message_count"] == 7
    assert result["top_level_count"] == 5
    assert result["reply_count"] == 2
    assert result["truncated"] is False
    parent = result["json"]["days"][0]["messages"][0]
    assert parent["ts"] == T1
    assert [r["ts"] for r in parent["replies"]] == [T1_REPLY, T1_REPLY2]
    assert [r["user_name"] for r in parent["replies"]] == ["Bob Smith", "Alice Chen"]
    assert all(r["is_thread_reply"] for r in parent["replies"])
    assert (
        parent["replies"][1]["markdown"]
        == "Thanks! I'll review the **owners** column this afternoon."
    )
    assert [r["time"] for r in parent["replies"]] == ["09:02", "09:03"]
    markdown = result["markdown"]
    assert "> **Bob Smith** (09:02): Checklist is in the shared drive; I added owners." in markdown
    assert "> **Alice Chen** (09:03): Thanks! I'll review the **owners** column this afternoon." in markdown
    assert "- **Messages:** 7 (5 top-level, 2 thread replies)" in markdown
    replies_call = http.calls("conversations.replies")[0]
    assert replies_call["params"] == {"channel": "C012AB3CD", "ts": T1, "limit": "200"}


def test_export_reply_budget_cuts_off_replies_and_marks_truncated(make_service):
    service, _, _, _ = make_service()
    result = service.export("general", include_replies=True, max_messages=6)
    assert result["top_level_count"] == 5
    assert result["reply_count"] == 1
    assert result["message_count"] == 6
    assert result["truncated"] is True
    assert any("max_messages" in warning for warning in result["warnings"])
    parent = result["json"]["days"][0]["messages"][0]
    assert [r["ts"] for r in parent["replies"]] == [T1_REPLY]


def test_export_include_replies_thread_not_found_is_a_warning(make_service):
    http = slack_http(
        **{
            "conversations.replies": lambda params, body: json_response(
                fixture_json("error_thread_not_found.json")
            )
        }
    )
    service, _, _, _ = make_service(http=http)
    result = service.export("general", include_replies=True)
    assert result["message_count"] == 5
    assert result["reply_count"] == 0
    assert result["truncated"] is False
    assert any("thread_not_found" in warning for warning in result["warnings"])
    parent = result["json"]["days"][0]["messages"][0]
    assert "replies" not in parent


# ── export: files on disk with policy checks ────────────────────────────────


def test_export_writes_markdown_and_json_to_policy_checked_path(make_service, tmp_path):
    service, _, _, _ = make_service()
    target = tmp_path / "exports" / "general-export.md"
    result = service.export(
        "general", oldest="2026-12-01", latest="2026-12-02", path=str(target)
    )
    resolved_md = target.resolve()
    resolved_json = target.with_suffix(".json").resolve()
    assert result["written"] is True
    assert result["path"] == str(resolved_md)
    assert result["json_path"] == str(resolved_json)
    assert "markdown" not in result
    assert "json" not in result
    assert result["message_count"] == 5
    assert result["files"] == [
        {"format": "markdown", "path": str(resolved_md), "bytes": result["markdown_bytes"]},
        {"format": "json", "path": str(resolved_json), "bytes": result["json_bytes"]},
    ]
    markdown_text = resolved_md.read_text(encoding="utf-8")
    assert markdown_text.startswith("# #general — Slack export")
    assert result["markdown_bytes"] == len(markdown_text.encode("utf-8"))
    doc = json.loads(resolved_json.read_text(encoding="utf-8"))
    assert doc["schema"] == "eva.slack-export/1"
    assert doc["message_count"] == 5
    assert doc["channel"]["name"] == "general"
    assert result["json_bytes"] == len(resolved_json.read_bytes())


def test_export_path_variants_json_and_extensionless(make_service, tmp_path):
    service, _, _, _ = make_service()
    json_target = tmp_path / "out.json"
    result = service.export("general", path=str(json_target))
    assert result["path"] == str((tmp_path / "out.md").resolve())
    assert result["json_path"] == str(json_target.resolve())
    assert (tmp_path / "out.md").exists()
    assert json_target.exists()

    plain = tmp_path / "transcript"
    result2 = service.export("general", path=str(plain))
    assert result2["path"] == str((tmp_path / "transcript.md").resolve())
    assert result2["json_path"] == str((tmp_path / "transcript.json").resolve())
    assert (tmp_path / "transcript.md").exists()
    assert (tmp_path / "transcript.json").exists()


def test_export_write_policy_denial_writes_nothing(make_service, tmp_path):
    target = tmp_path / "denied" / "general.md"
    json_target = target.with_suffix(".json")
    policy = FakePolicy(denied_writes={str(json_target.resolve())})
    service, _, _, _ = make_service(policy=policy)
    with pytest.raises(Exception) as info:
        service.export("general", path=str(target))
    err = info.value
    assert getattr(err, "reason", None) == "write_denied"
    assert "Write denied" in str(err)
    assert not target.exists()
    assert not json_target.exists()


def test_export_empty_window_and_invalid_window(make_service):
    http = slack_http(
        **{
            "conversations.history": lambda params, body: json_response(
                fixture_json("conversations_history_empty.json")
            )
        }
    )
    service, _, _, _ = make_service(http=http)
    result = service.export("C012AB3CD", oldest="2026-12-05", latest="2026-12-05")
    assert result["message_count"] == 0
    assert result["top_level_count"] == 0
    assert result["days"] == []
    assert result["day_count"] == 0
    assert result["json"]["days"] == []
    assert "No messages in this window." in result["markdown"]
    assert result["markdown"].startswith("# C012AB3CD — Slack export")

    service2, http2, _, _ = make_service()
    with pytest.raises(ValueError) as info:
        service2.export("general", oldest="2026-12-02", latest="2026-12-01")
    assert "oldest must be on or before latest" in str(info.value)
    with pytest.raises(ValueError):
        service2.export("general", oldest="nonsense")
    assert http2.requests == []


def test_export_unknown_channel_is_channel_not_found(make_service):
    service, _, _, _ = make_service()
    with pytest.raises(Exception) as info:
        service.export("missing-channel")
    assert getattr(info.value, "reason", None) == "channel_not_found"
