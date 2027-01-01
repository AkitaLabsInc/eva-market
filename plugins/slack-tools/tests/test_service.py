"""Offline tests for SlackService: channels, users, resolution, cache, history, thread, search, post."""

from __future__ import annotations

import pytest
from conftest import (
    BOT_ENV,
    BOT_TOKEN,
    PAGE2_CHANNELS,
    PAGE2_HISTORY,
    PAGE2_SEARCH,
    PAGE2_USERS,
    T1,
    T1_REPLY,
    T1_REPLY2,
    T2,
    T3,
    T4,
    T5,
    USER_TOKEN,
    fixture_json,
    json_response,
    slack_http,
)

# ── channels ────────────────────────────────────────────────────────────────


def test_list_channels_parses_shape_and_paginates(make_service):
    service, http, _, _ = make_service()
    page1 = service.list_channels()
    assert page1["count"] == 3
    assert page1["next_cursor"] == PAGE2_CHANNELS
    assert page1["has_more"] is True
    assert [c["name"] for c in page1["channels"]] == ["general", "random", "leadership"]
    assert page1["channels"][0] == {
        "id": "C012AB3CD",
        "name": "general",
        "is_private": False,
        "is_archived": False,
        "is_member": True,
        "topic": "Company-wide announcements and work-based matters",
        "purpose": "This channel is for team-wide communication and announcements.",
        "member_count": 12,
    }
    leadership = page1["channels"][2]
    assert leadership["id"] == "G0PRIV001"
    assert leadership["is_private"] is True
    assert leadership["member_count"] == 4
    call = http.calls("conversations.list")[0]
    assert call["params"] == {
        "types": "public_channel,private_channel",
        "limit": "50",
        "exclude_archived": "true",
    }
    assert call["headers"]["Authorization"] == f"Bearer {BOT_TOKEN}"

    page2 = service.list_channels(cursor=page1["next_cursor"], limit=10)
    assert page2["count"] == 1
    assert page2["channels"][0]["id"] == "C0FALCON99"
    assert page2["channels"][0]["name"] == "project-falcon"
    assert page2["next_cursor"] is None
    assert page2["has_more"] is False
    assert http.calls("conversations.list")[1]["params"] == {
        "types": "public_channel,private_channel",
        "limit": "10",
        "exclude_archived": "true",
        "cursor": PAGE2_CHANNELS,
    }


def test_list_channels_public_only_archived_and_limit_clamp(make_service):
    service, http, _, _ = make_service()
    service.list_channels(include_private=False, include_archived=True, limit=999)
    params = http.calls("conversations.list")[0]["params"]
    assert params["types"] == "public_channel"
    assert params["exclude_archived"] == "false"
    assert params["limit"] == "200"
    service.list_channels(limit=0)
    assert http.calls("conversations.list")[1]["params"]["limit"] == "1"


def test_list_channels_rejects_malformed_payload(make_service):
    service, _, _, _ = make_service(
        http=slack_http(**{"conversations.list": {"ok": True, "channels": "nope"}})
    )
    with pytest.raises(Exception) as info:
        service.list_channels()
    assert getattr(info.value, "reason", None) == "parse"
    assert "channels list" in str(info.value)


# ── users ───────────────────────────────────────────────────────────────────


def test_list_users_parses_email_visibility_and_paginates(make_service):
    service, http, _, _ = make_service()
    page1 = service.list_users()
    assert page1["count"] == 2
    assert page1["next_cursor"] == PAGE2_USERS
    egon, alice = page1["users"]
    assert egon["id"] == "U012A3CDE"
    assert egon["name"] == "espengler"
    assert egon["real_name"] == "Egon Spengler"
    assert egon["email"] == "egon@ghostbusters.example.com"
    assert egon["is_bot"] is False and egon["deleted"] is False
    assert alice["name"] == "alice"
    assert alice["display_name"] == "Alice Chen"
    assert alice["email"] == "alice@acme.example.com"
    assert alice["title"] == "Head of Operations"
    assert alice["timezone"] == "America/New_York"

    page2 = service.list_users(cursor=PAGE2_USERS)
    users = {user["id"]: user for user in page2["users"]}
    assert page2["next_cursor"] is None
    assert users["U0BOB00001"]["email"] is None  # email hidden by workspace settings
    assert users["U0BOT00001"]["is_bot"] is True
    assert users["U0DEL00001"]["deleted"] is True
    assert users["U0DEL00001"]["email"] is None
    assert http.calls("users.list")[1]["params"] == {"limit": "50", "cursor": PAGE2_USERS}


# ── channel resolution and cache ────────────────────────────────────────────


def test_resolve_channel_by_name_uses_cached_directory(make_service):
    service, http, _, _ = make_service()
    first = service.resolve_channel("general")
    assert first["id"] == "C012AB3CD"
    assert first["name"] == "general"
    again = service.resolve_channel("#General")
    falcon = service.resolve_channel("project-falcon")
    assert again["id"] == "C012AB3CD"
    assert falcon["id"] == "C0FALCON99"
    # The full directory (both pages) is fetched once; later resolutions are cache hits.
    assert http.count("conversations.list") == 2
    assert [call["params"].get("cursor") for call in http.calls("conversations.list")] == [
        None,
        PAGE2_CHANNELS,
    ]


def test_channel_cache_expires_with_ttl(make_service):
    clock = {"now": 1798750800.0}
    service, http, _, _ = make_service(clock=lambda: clock["now"])
    service.resolve_channel("general")
    service.resolve_channel("random")
    assert http.count("conversations.list") == 2
    clock["now"] += 3600  # default TTL is 900s
    service.resolve_channel("general")
    assert http.count("conversations.list") == 4


def test_cache_ttl_zero_disables_channel_and_user_caching(make_service):
    service, http, _, _ = make_service(
        settings={"channels_cache_ttl_seconds": 0, "users_cache_ttl_seconds": 0}
    )
    service.resolve_channel("general")
    service.resolve_channel("general")
    assert http.count("conversations.list") == 4
    service.history("general")
    service.history("general")
    assert http.count("users.list") == 4


def test_cache_file_lives_under_data_dir(make_service):
    service, _, fake_services, _ = make_service()
    service.resolve_channel("general")
    expected = fake_services.data_dir / "slack-cache.sqlite3"
    assert service.cache.path == expected
    assert expected.exists()


def test_resolve_channel_by_id_skips_network_and_enriches_from_cache(make_service):
    service, http, _, _ = make_service()
    cold = service.resolve_channel("C0FALCON99")
    assert cold["id"] == "C0FALCON99"
    assert cold["name"] is None
    assert http.count("conversations.list") == 0
    service.resolve_channel("general")  # warm the directory cache
    warm = service.resolve_channel("C0FALCON99")
    assert warm["name"] == "project-falcon"
    assert warm["topic"] == "Project Falcon launch"
    assert warm["member_count"] == 6
    assert http.count("conversations.list") == 2


def test_resolve_channel_unknown_name_and_blank_values(make_service):
    service, _, _, _ = make_service()
    with pytest.raises(Exception) as info:
        service.resolve_channel("no-such-channel")
    err = info.value
    assert getattr(err, "reason", None) == "channel_not_found"
    assert "slack_channels" in str(err)
    assert "no-such-channel" in str(err)
    with pytest.raises(ValueError):
        service.resolve_channel("   ")
    with pytest.raises(ValueError):
        service.resolve_channel("#")


def test_channel_directory_falls_back_to_public_channels_without_groups_scope(make_service):
    def conversations_list(params, body):
        if "private_channel" in params.get("types", ""):
            return json_response(fixture_json("error_missing_scope.json"))
        return json_response(fixture_json("conversations_list_page2.json"))

    http = slack_http(**{"conversations.list": conversations_list})
    service, http, _, _ = make_service(http=http)
    channel = service.resolve_channel("project-falcon")
    assert channel["id"] == "C0FALCON99"
    types = [call["params"]["types"] for call in http.calls("conversations.list")]
    assert types == ["public_channel,private_channel", "public_channel"]


def test_user_directory_is_cached_between_history_calls(make_service):
    clock = {"now": 1798750800.0}
    service, http, _, _ = make_service(clock=lambda: clock["now"])
    service.history("C012AB3CD")
    assert http.count("users.list") == 2  # two pages fetched once
    service.history("C012AB3CD")
    assert http.count("users.list") == 2  # cache hit
    clock["now"] += 7200
    service.history("C012AB3CD")
    assert http.count("users.list") == 4  # refetched after TTL


# ── history ─────────────────────────────────────────────────────────────────


def test_history_by_name_maps_messages_and_passes_window(make_service):
    service, http, _, _ = make_service()
    result = service.history("general", oldest="2026-12-01", latest="2026-12-02", limit=2)
    assert result["channel"] == {"id": "C012AB3CD", "name": "general", "is_private": False}
    assert result["count"] == 3
    assert result["has_more"] is True
    assert result["next_cursor"] == PAGE2_HISTORY
    messages = result["messages"]
    assert [m["ts"] for m in messages] == [T5, T4, T3]
    join = messages[0]
    assert join["subtype"] == "channel_join"
    assert join["user"] == "U0NEW00001"
    assert join["user_name"] == "U0NEW00001"  # not in the directory → id fallback
    day_two = messages[1]
    assert day_two["user"] == "U061F7AUR"
    assert day_two["user_name"] == "Alice Chen"
    assert day_two["datetime"] == "2026-12-02T10:30:00Z"
    assert day_two["text"].startswith("Day two update")
    assert day_two["thread_ts"] is None
    assert day_two["reply_count"] == 0
    assert day_two["is_thread_parent"] is False
    assert day_two["is_thread_reply"] is False
    egon = messages[2]
    assert egon["user_name"] == "Egon Spengler"
    assert egon["text"].startswith("Snippet:")
    call = http.calls("conversations.history")[0]
    assert call["params"] == {
        "channel": "C012AB3CD",
        "limit": "2",
        "oldest": "1796083200.000000",   # 2026-12-01 00:00:00 UTC
        "latest": "1796255999.999999",   # 2026-12-02 23:59:59.999999 UTC
        "inclusive": "true",
    }


def test_history_page_two_with_cursor_includes_thread_info(make_service):
    service, http, _, _ = make_service()
    page = service.history("general", cursor=PAGE2_HISTORY)
    assert [m["ts"] for m in page["messages"]] == [T2, T1]
    bob, parent = page["messages"]
    assert bob["user_name"] == "Bob Smith"
    assert bob["text"] == "I'll own the <#C0FALCON99|project-falcon> checklist. cc <@U012A3CDE>"
    assert parent["user_name"] == "Alice Chen"
    assert parent["thread_ts"] == T1
    assert parent["reply_count"] == 2
    assert parent["is_thread_parent"] is True
    assert parent["is_thread_reply"] is False
    assert page["has_more"] is False
    assert page["next_cursor"] is None
    assert http.calls("conversations.history")[0]["params"]["cursor"] == PAGE2_HISTORY


def test_history_by_channel_id_skips_directory_and_accepts_iso_datetimes(make_service):
    service, http, _, _ = make_service()
    result = service.history(
        "C012AB3CD", oldest="2026-12-01T09:00:00Z", latest="2026-12-01T09:05:00Z"
    )
    assert result["channel"] == {"id": "C012AB3CD", "name": None, "is_private": False}
    assert http.count("conversations.list") == 0
    params = http.calls("conversations.history")[0]["params"]
    assert params["oldest"] == "1796115600.000000"
    assert params["latest"] == "1796115900.000000"
    assert params["inclusive"] == "true"


def test_history_degrades_to_user_ids_when_users_list_lacks_scope(make_service):
    http = slack_http(
        **{"users.list": lambda params, body: json_response(fixture_json("error_missing_scope.json"))}
    )
    service, _, _, _ = make_service(http=http)
    result = service.history("general")
    assert [m["user_name"] for m in result["messages"]] == ["U0NEW00001", "U061F7AUR", "U012A3CDE"]
    assert result["warnings"]
    assert "users.list was unavailable" in result["warnings"][0]
    assert "users:read" in result["warnings"][0]


def test_history_surfaces_not_in_channel_and_parse_errors(make_service):
    service, _, _, _ = make_service(
        http=slack_http(
            **{"conversations.history": lambda params, body: json_response(fixture_json("error_not_in_channel.json"))}
        )
    )
    with pytest.raises(Exception) as info:
        service.history("general")
    assert getattr(info.value, "reason", None) == "not_in_channel"
    assert "/invite" in str(info.value)

    service, _, _, _ = make_service(
        http=slack_http(**{"conversations.history": {"ok": True, "messages": None}})
    )
    with pytest.raises(Exception) as info:
        service.history("general")
    assert getattr(info.value, "reason", None) == "parse"
    assert "messages list" in str(info.value)


def test_history_validates_window_before_calling_history(make_service):
    service, http, _, _ = make_service()
    with pytest.raises(ValueError) as info:
        service.history("general", oldest="2026-12-02", latest="2026-12-01")
    assert "oldest must be on or before latest" in str(info.value)
    with pytest.raises(ValueError) as info:
        service.history("general", oldest="yesterday")
    assert "Slack timestamp" in str(info.value)
    assert http.count("conversations.history") == 0


# ── thread ──────────────────────────────────────────────────────────────────


def test_thread_returns_parent_and_replies(make_service):
    service, http, _, _ = make_service()
    result = service.thread("general", T1)
    assert result["channel"] == {"id": "C012AB3CD", "name": "general", "is_private": False}
    assert result["thread_ts"] == T1
    assert result["parent"]["ts"] == T1
    assert result["parent"]["user_name"] == "Alice Chen"
    assert result["parent"]["is_thread_parent"] is True
    assert result["parent"]["reply_count"] == 2
    assert [r["ts"] for r in result["replies"]] == [T1_REPLY, T1_REPLY2]
    assert [r["user_name"] for r in result["replies"]] == ["Bob Smith", "Alice Chen"]
    assert all(r["is_thread_reply"] for r in result["replies"])
    assert all(not r["is_thread_parent"] for r in result["replies"])
    assert result["replies"][0]["text"] == "Checklist is in the shared drive; I added owners."
    assert result["replies"][1]["text"] == "Thanks! I'll review the *owners* column this afternoon."
    assert result["count"] == 2
    assert result["has_more"] is False
    assert result["next_cursor"] is None
    call = http.calls("conversations.replies")[0]
    assert call["params"] == {"channel": "C012AB3CD", "ts": T1, "limit": "50"}


def test_thread_cursor_page_has_no_parent_and_keeps_replies(make_service):
    def replies(params, body):
        if params.get("cursor") == "thread-page-2":
            return json_response(
                {
                    "ok": True,
                    "messages": [
                        {
                            "type": "message",
                            "user": "U061F7AUR",
                            "text": "second page reply",
                            "ts": "1796115800.000400",
                            "thread_ts": T1,
                        }
                    ],
                    "has_more": False,
                    "response_metadata": {"next_cursor": ""},
                }
            )
        return json_response(fixture_json("conversations_replies.json"))

    service, http, _, _ = make_service(http=slack_http(**{"conversations.replies": replies}))
    result = service.thread("general", T1, cursor="thread-page-2")
    assert result["parent"] is None
    assert [r["ts"] for r in result["replies"]] == ["1796115800.000400"]
    assert result["replies"][0]["is_thread_reply"] is True
    assert result["count"] == 1
    assert http.calls("conversations.replies")[0]["params"]["cursor"] == "thread-page-2"


def test_thread_validates_ts_and_surfaces_thread_not_found(make_service):
    service, http, _, _ = make_service()
    with pytest.raises(ValueError) as info:
        service.thread("general", "msg-1")
    assert "ts must be a Slack message timestamp" in str(info.value)
    assert http.requests == []

    service, _, _, _ = make_service(
        http=slack_http(
            **{"conversations.replies": lambda params, body: json_response(fixture_json("error_thread_not_found.json"))}
        )
    )
    with pytest.raises(Exception) as info:
        service.thread("general", T1)
    assert getattr(info.value, "reason", None) == "thread_not_found"


# ── search ──────────────────────────────────────────────────────────────────


def test_search_requires_user_token_with_clear_error(make_service):
    service, http, _, _ = make_service(secrets={BOT_ENV: BOT_TOKEN})
    with pytest.raises(Exception) as info:
        service.search("launch")
    err = info.value
    assert getattr(err, "reason", None) == "missing_user_token"
    text = str(err)
    assert "EVA_SLACK_USER_TOKEN" in text
    assert "search:read" in text
    assert "bot token" in text.lower()
    assert http.requests == []


def test_search_uses_user_token_and_maps_matches(make_service):
    service, http, _, _ = make_service()
    result = service.search("launch", limit=2, sort="timestamp", sort_dir="desc")
    assert result["query"] == "launch"
    assert result["count"] == 2
    assert result["total"] == 5
    assert result["page"] == 1
    assert result["page_count"] == 3
    assert result["next_cursor"] == PAGE2_SEARCH
    assert result["has_more"] is True
    first = result["messages"][0]
    assert first["ts"] == T4
    assert first["datetime"] == "2026-12-02T10:30:00Z"
    assert first["user"] == "U061F7AUR"
    assert first["user_name"] == "Alice Chen"
    assert first["channel"] == {"id": "C012AB3CD", "name": "general", "is_private": False}
    assert first["permalink"] == "https://acme.slack.com/archives/C012AB3CD/p1796207400000700"
    second = result["messages"][1]
    assert second["channel"]["name"] == "project-falcon"
    assert second["user_name"] == "Bob Smith"
    call = http.calls("search.messages")[0]
    assert call["headers"]["Authorization"] == f"Bearer {USER_TOKEN}"
    assert call["params"] == {"query": "launch", "count": "2", "sort": "timestamp", "sort_dir": "desc"}
    assert http.count("conversations.list") == 0


def test_search_page_and_cursor_params_and_validation(make_service):
    service, http, _, _ = make_service()
    service.search("launch", limit=5, page=2)
    assert http.calls("search.messages")[0]["params"]["page"] == "2"
    service.search("launch", limit=5, cursor=PAGE2_SEARCH)
    second = http.calls("search.messages")[1]["params"]
    assert second["cursor"] == PAGE2_SEARCH
    assert "page" not in second
    with pytest.raises(ValueError):
        service.search("launch", page=0)
    with pytest.raises(ValueError):
        service.search("launch", page=101)
    with pytest.raises(ValueError):
        service.search("   ")
    with pytest.raises(ValueError):
        service.search("x" * 1001)
    with pytest.raises(ValueError):
        service.search("launch", sort="newest")
    with pytest.raises(ValueError):
        service.search("launch", sort_dir="up")
    assert http.count("search.messages") == 2


def test_search_missing_scope_maps_to_hint(make_service):
    http = slack_http(
        **{"search.messages": lambda params, body: json_response(fixture_json("error_missing_scope.json"))}
    )
    service, _, _, _ = make_service(http=http)
    with pytest.raises(Exception) as info:
        service.search("launch")
    assert getattr(info.value, "reason", None) == "missing_scope"
    assert "search:read" in str(info.value)
    assert "EVA_SLACK_USER_TOKEN" in str(info.value)


# ── post ────────────────────────────────────────────────────────────────────


def test_post_resolves_channel_and_posts_json(make_service):
    service, http, _, _ = make_service()
    result = service.post("project-falcon", "Launch checklist is green.")
    assert result == {
        "ok": True,
        "channel": "C0FALCON99",
        "channel_name": "project-falcon",
        "ts": "1796208600.000900",
        "thread_ts": None,
        "text": "Launch checklist is green.",
        "message_text": "Launch checklist is green.",
    }
    call = http.calls("chat.postMessage")[0]
    assert call["http_method"] == "POST"
    assert call["json"] == {"channel": "C0FALCON99", "text": "Launch checklist is green."}
    assert call["headers"]["Authorization"] == f"Bearer {BOT_TOKEN}"
    assert http.calls("conversations.list")


def test_post_thread_reply_sends_thread_ts(make_service):
    service, http, _, _ = make_service()
    result = service.post("C0FALCON99", "In thread", thread_ts=T1)
    assert result["thread_ts"] == T1
    assert result["channel"] == "C0FALCON99"
    assert result["channel_name"] is None
    assert http.calls("chat.postMessage")[0]["json"] == {
        "channel": "C0FALCON99",
        "text": "In thread",
        "thread_ts": T1,
    }


def test_post_validates_text_and_thread_ts_before_any_request(make_service):
    service, http, _, _ = make_service()
    with pytest.raises(ValueError):
        service.post("general", "   ")
    with pytest.raises(ValueError) as info:
        service.post("general", "x" * 40001)
    assert "too long" in str(info.value)
    with pytest.raises(ValueError) as info:
        service.post("general", "hi", thread_ts="abc")
    assert "thread_ts must be a Slack timestamp" in str(info.value)
    assert http.requests == []


def test_post_not_in_channel_is_reported_with_invite_hint(make_service):
    http = slack_http(
        **{"chat.postMessage": lambda params, body: json_response(fixture_json("error_not_in_channel.json"))}
    )
    service, _, _, _ = make_service(http=http)
    with pytest.raises(Exception) as info:
        service.post("general", "hello")
    assert getattr(info.value, "reason", None) == "not_in_channel"
    assert "/invite" in str(info.value)


# ── tokens ──────────────────────────────────────────────────────────────────


def test_missing_bot_token_is_a_clear_not_configured_error(make_service):
    service, http, _, _ = make_service(secrets={})
    for call in (
        lambda: service.list_channels(),
        lambda: service.list_users(),
        lambda: service.history("general"),
        lambda: service.thread("general", T1),
        lambda: service.post("general", "hi"),
        lambda: service.export("general"),
    ):
        with pytest.raises(Exception) as info:
            call()
        err = info.value
        assert getattr(err, "reason", None) == "not_configured"
        assert "EVA_SLACK_BOT_TOKEN" in str(err)
    assert http.requests == []


def test_profile_secret_preferred_over_environment_with_env_fallback(make_service, monkeypatch):
    monkeypatch.setenv(BOT_ENV, "xoxb" + "-env-fallback-token")
    service, http, _, _ = make_service(secrets={BOT_ENV: BOT_TOKEN})
    service.list_channels()
    assert http.requests[0]["headers"]["Authorization"] == f"Bearer {BOT_TOKEN}"

    service2, http2, _, _ = make_service(secrets={})
    service2.list_channels()
    assert http2.requests[0]["headers"]["Authorization"] == "Bearer xoxb-env-fallback-token"
    assert "xoxb-env-fallback-token" not in http2.requests[0]["url"]


def test_tokens_never_appear_in_results_or_errors(make_service):
    http = slack_http(
        **{"users.list": lambda params, body: json_response(fixture_json("error_invalid_auth.json"))}
    )
    service, _, _, _ = make_service(http=http)
    with pytest.raises(Exception) as info:
        service.history("C012AB3CD")
    text = str(info.value)
    assert BOT_TOKEN not in text
    assert USER_TOKEN not in text
    # service.scrub removes literal token values too
    cleaned = service.scrub(f"leak {BOT_TOKEN} / {USER_TOKEN}")
    assert cleaned == "leak [REDACTED] / [REDACTED]"


def test_service_config_settings_are_clamped(make_service):
    service, _, _, _ = make_service(
        settings={
            "channels_cache_ttl_seconds": -5,
            "users_cache_ttl_seconds": 999999,
            "default_limit": 9999,
            "max_export_messages": 999999,
            "timezone": "Not/AZone",
            "rate_limit_max_wait_seconds": 9999,
        }
    )
    assert service.config["channels_cache_ttl_seconds"] == 0
    assert service.config["users_cache_ttl_seconds"] == 86400
    assert service.config["default_limit"] == 200
    assert service.config["max_export_messages"] == 20000
    assert service.config["timezone"] == "Not/AZone"  # stored as configured
    assert service.timezone_name == "UTC"  # invalid zone falls back to UTC
    assert service.config["rate_limit_max_wait_seconds"] == 120
