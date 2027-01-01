"""Offline tests for SDK tool declarations, TestHost tool calls and the CLI."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from conftest import (
    CREDS,
    TOKEN,
    FakeHttp,
    FakePolicy,
    fixture_json,
    fixture_text,
    json_response,
    meetings_route,
    participants_route,
    recording_detail_route,
    recordings_route,
    token_route,
    transcript_download_route,
)

from hermes_sdk import ToolError
from hermes_sdk.commands import CliCommand
from hermes_sdk.tools import ArgumentError


def _routes(*extra):
    return [token_route(), *extra]


# ── declarations ─────────────────────────────────────────────────────────────


def test_tools_and_cli_are_declared(plugin_module):
    tools = {tool.name: tool for tool in plugin_module.plugin.tools}
    assert set(tools) == {
        "zoom_meetings",
        "zoom_meeting_create",
        "zoom_meeting_update",
        "zoom_meeting_delete",
        "zoom_recordings",
        "zoom_transcript",
        "zoom_participants",
    }
    assert all(tool.toolset == "zoom" for tool in tools.values())
    for tool in tools.values():
        assert tool.summary and tool.__doc__
    cli_names = {
        ext.name for ext in plugin_module.plugin.extensions if isinstance(ext, CliCommand)
    }
    assert {"zoom", "zoom meetings", "zoom recordings", "zoom transcript", "zoom status"} <= cli_names
    for model_name in (
        "MeetingsParams",
        "MeetingCreateParams",
        "MeetingUpdateParams",
        "MeetingDeleteParams",
        "RecordingsParams",
        "TranscriptParams",
        "ParticipantsParams",
    ):
        model = getattr(plugin_module, model_name)
        assert issubclass(model, plugin_module.ToolParams)

    meetings_schema = tools["zoom_meetings"].schema["parameters"]["properties"]
    assert {"type", "limit", "timezone"} <= set(meetings_schema)
    create_schema = tools["zoom_meeting_create"].schema["parameters"]["properties"]
    assert {
        "topic", "start_time", "duration", "timezone", "agenda", "waiting_room",
        "join_before_host", "mute_upon_entry", "auto_recording", "host_video",
        "participant_video",
    } <= set(create_schema)
    update_schema = tools["zoom_meeting_update"].schema["parameters"]["properties"]
    assert {"meeting_id", "topic", "start_time", "duration", "waiting_room"} <= set(update_schema)
    transcript_schema = tools["zoom_transcript"].schema["parameters"]["properties"]
    assert {"meeting_id", "recording_id", "save_path", "save_format"} <= set(transcript_schema)
    assert set(tools["zoom_transcript"].schema["parameters"]["properties"]["save_format"]["enum"]) == {
        "text", "turns", "vtt"
    }


# ── tools through TestHost ───────────────────────────────────────────────────


def test_tool_unconfigured_returns_toolerror_naming_env(make_host):
    host = make_host(secrets={}, http=FakeHttp())
    with host:
        for name, arguments in (
            ("zoom_meetings", {}),
            ("zoom_meeting_create", {"topic": "Hi", "start_time": "2027-01-05T10:00:00Z"}),
            ("zoom_meeting_delete", {"meeting_id": 123}),
            ("zoom_recordings", {}),
            ("zoom_transcript", {"meeting_id": 123}),
            ("zoom_participants", {"meeting_id": 123}),
        ):
            result = host.call_tool(name, arguments)
            assert isinstance(result, ToolError), name
            assert result.details["reason"] == "not_configured"
            for env_name in ("EVA_ZOOM_ACCOUNT_ID", "EVA_ZOOM_CLIENT_ID", "EVA_ZOOM_CLIENT_SECRET"):
                assert env_name in result.message


def test_tool_zoom_meetings_and_cache(make_host):
    http = FakeHttp(_routes(meetings_route()))
    host = make_host(http=http)
    with host:
        result = host.call_tool("zoom_meetings", {"type": "upcoming", "limit": 3, "timezone": "America/New_York"})
        assert result["count"] == 3
        assert result["meetings"][0]["id"] == 97763643886
        assert result["meetings"][0]["start_time_local"] == "2027-01-05T10:00:00-05:00"
        assert result["cached"] is False
        again = host.call_tool("zoom_meetings", {"type": "upcoming", "limit": 3, "timezone": "America/New_York"})
        assert again["cached"] is True
    assert http.count("/users/me/meetings", "GET") == 1
    assert http.count("zoom.us/oauth/token", "POST") == 1
    assert TOKEN not in json.dumps(result)


def test_tool_zoom_meeting_create_update_delete(make_host):
    http = FakeHttp(
        _routes(
            ("POST", "/users/me/meetings", json_response(fixture_json("meeting_create_response.json"), status=201)),
            ("PATCH", "/meetings/93123456789", _204()),
            ("DELETE", "/meetings/93123456789", _204()),
        )
    )
    host = make_host(http=http)
    with host:
        created = host.call_tool(
            "zoom_meeting_create",
            {
                "topic": "Q1 Planning Meeting",
                "start_time": "2027-01-05T10:00:00",
                "timezone": "America/New_York",
                "duration": 60,
                "agenda": "Discuss Q1 goals",
                "waiting_room": True,
                "join_before_host": False,
            },
        )
        assert created["created"] is True
        assert created["id"] == 93123456789
        assert created["join_url"].startswith("https://zoom.us/j/")
        assert "start_url" not in created
        post = [r for r in http.requests if r["method"] == "POST" and r["path"] == "/v2/users/me/meetings"][0]
        assert post["json"]["start_time"] == "2027-01-05T15:00:00Z"
        assert post["json"]["settings"] == {"waiting_room": True, "join_before_host": False}

        updated = host.call_tool(
            "zoom_meeting_update",
            {"meeting_id": 93123456789, "topic": "Q1 Planning - Updated", "duration": 90},
        )
        assert updated["updated"] is True
        assert updated["changes"] == ["topic", "duration"]

        deleted = host.call_tool("zoom_meeting_delete", {"meeting_id": 93123456789})
        assert deleted["deleted"] is True
    assert http.count("/meetings/93123456789", "PATCH") == 1
    assert http.count("/meetings/93123456789", "DELETE") == 1


def _204():
    from hermes_sdk import HttpResponse

    return HttpResponse(status=204, headers={}, body=b"")


def test_tool_zoom_recordings(make_host):
    http = FakeHttp(_routes(recordings_route()))
    host = make_host(http=http)
    with host:
        result = host.call_tool(
            "zoom_recordings",
            {"from_date": "2026-12-02", "to_date": "2027-01-01", "limit": 10},
        )
        assert result["count"] == 2
        assert result["meetings"][0]["transcript_status"] == "available"
        assert result["meetings"][1]["transcript_status"] == "unavailable"
        assert result["meetings"][0]["files"][0]["download_url"].startswith("https://")
    assert TOKEN not in json.dumps(result)


def test_tool_zoom_transcript_with_relative_save(make_host):
    http = FakeHttp(_routes(recording_detail_route("97763643886"), transcript_download_route()))
    host = make_host(http=http)
    with host:
        result = host.call_tool(
            "zoom_transcript",
            {"meeting_id": 97763643886, "save_path": "transcripts/weekly.txt", "save_format": "text"},
        )
        assert result["turn_count"] == 4
        assert result["speakers"] == ["John Doe", "Jane Smith", "Guest Speaker"]
        assert result["saved_format"] == "text"
        saved_path = Path(result["saved_to"])
        assert saved_path == (host.services.data_dir / "transcripts" / "weekly.txt").resolve()
        assert saved_path.read_text(encoding="utf-8") == result["text"]
        second = host.call_tool("zoom_transcript", {"meeting_id": 97763643886})
        assert second["cached"] is True
        assert second["saved_to"] is None
    assert http.count("/rec/download/placeholder-vtt", "GET") == 1
    assert TOKEN not in json.dumps(result)


def test_tool_zoom_participants(make_host):
    http = FakeHttp(_routes(participants_route()))
    host = make_host(http=http)
    with host:
        result = host.call_tool("zoom_participants", {"meeting_id": "aDYlohsHRtCd4ii1uC2+hA==", "limit": 50})
        assert result["count"] == 3
        assert result["participants"][0]["name"] == "John Doe"
        assert result["participants"][1]["email"] is None
    api = [r for r in http.requests if r["path"].startswith("/v2/report/meetings/")][0]
    assert api["path"] == "/v2/report/meetings/aDYlohsHRtCd4ii1uC2%252BhA%253D%253D/participants"
    assert api["params"]["page_size"] == "50"


def test_tool_argument_validation_is_strict(make_host):
    host = make_host(http=FakeHttp())
    with host:
        with pytest.raises(ArgumentError):
            host.call_tool("zoom_meetings", {"bogus": 1})
        with pytest.raises(ArgumentError):
            host.call_tool("zoom_meetings", {"type": "someday"})
        with pytest.raises(ArgumentError):
            host.call_tool("zoom_meetings", {"limit": "twenty"})
        with pytest.raises(ArgumentError):
            host.call_tool("zoom_meeting_create", {"topic": "Missing start"})
        with pytest.raises(ArgumentError):
            host.call_tool("zoom_meeting_create", {"topic": "", "start_time": "2027-01-05T10:00:00Z"})
        with pytest.raises(ArgumentError):
            host.call_tool(
                "zoom_meeting_create",
                {"topic": "Too long", "start_time": "2027-01-05T10:00:00Z", "duration": 1441},
            )
        with pytest.raises(ArgumentError):
            host.call_tool("zoom_transcript", {"meeting_id": 1, "save_format": "pdf"})
        with pytest.raises(ArgumentError):
            host.call_tool("zoom_meetings", {"limit": True})


def test_tool_maps_service_errors_to_toolerror(make_host):
    http = FakeHttp(
        _routes(
            ("GET", "/meetings/404404/recordings", json_response(fixture_json("error_404.json"), status=404)),
        )
    )
    host = make_host(http=http)
    with host:
        bad_time = host.call_tool(
            "zoom_meeting_create",
            {"topic": "Bad time", "start_time": "tomorrow morning"},
        )
        assert isinstance(bad_time, ToolError)
        assert bad_time.details["reason"] == "invalid_arguments"
        assert "start_time" in bad_time.message

        no_changes = host.call_tool("zoom_meeting_update", {"meeting_id": 123})
        assert isinstance(no_changes, ToolError)
        assert no_changes.details["reason"] == "invalid_arguments"

        missing = host.call_tool("zoom_transcript", {"meeting_id": 404404})
        assert isinstance(missing, ToolError)
        assert missing.details["reason"] == "not_found"
        assert "HTTP 404" in missing.message
        assert "Meeting does not exist" in missing.message
        assert TOKEN not in missing.message
        assert CREDS["EVA_ZOOM_CLIENT_SECRET"] not in missing.message


# ── CLI ──────────────────────────────────────────────────────────────────────


def test_cli_root_help_and_status(make_host):
    host = make_host(secrets={}, http=FakeHttp())
    with host:
        root = host.run_command("zoom", [])
        assert root.status == 0
        assert "eva zoom meetings" in root.text
        assert "EVA_ZOOM_ACCOUNT_ID" in root.text

        status = host.run_command("zoom status", [])
        assert status.status == 0
        assert "Configured: no" in status.text
        assert "EVA_ZOOM_ACCOUNT_ID" in status.text
        assert CREDS["EVA_ZOOM_CLIENT_SECRET"] not in status.text

    http = FakeHttp(_routes(meetings_route()))
    configured = make_host(http=http)
    with configured:
        before = configured.run_command("zoom status", [])
        assert "Configured: yes" in before.text
        assert "Token cached in memory: no" in before.text
        meetings = configured.run_command("zoom meetings", [])
        assert meetings.status == 0
        after = configured.run_command("zoom status", [])
        assert "Token cached in memory: yes" in after.text
        assert "expires in" in after.text
        assert "Default timezone: UTC" in after.text
        assert TOKEN not in after.text


def test_cli_meetings_table_and_json(make_host):
    http = FakeHttp(_routes(meetings_route()))
    host = make_host(http=http)
    with host:
        table = host.run_command("zoom meetings", ["--type", "upcoming", "--limit", "2"])
        assert table.status == 0
        assert "Zoom meetings (upcoming)" in table.text
        assert "Weekly planning" in table.text
        assert "Design review" in table.text
        assert "2027-01-05T15:00:00+00:00" in table.text
        assert "times in UTC" in table.text

        as_json = host.run_command("zoom meetings", ["--type", "upcoming", "--limit", "3", "--timezone", "Asia/Tokyo", "--json"])
        assert as_json.status == 0
        payload = json.loads(as_json.text)
        assert payload["timezone"] == "Asia/Tokyo"
        assert payload["count"] == 3
        assert payload["meetings"][0]["start_time_local"] == "2027-01-06T00:00:00+09:00"


def test_cli_recordings_table_and_json(make_host):
    http = FakeHttp(_routes(recordings_route()))
    host = make_host(http=http)
    with host:
        table = host.run_command("zoom recordings", ["--from-date", "2026-12-02", "--to-date", "2027-01-01"])
        assert table.status == 0
        assert "Zoom cloud recordings 2026-12-02..2027-01-01" in table.text
        assert "Weekly planning" in table.text
        assert "available" in table.text and "unavailable" in table.text
        as_json = host.run_command("zoom recordings", ["--from-date", "2026-12-02", "--to-date", "2027-01-01", "--limit", "1", "--json"])
        assert as_json.status == 0
        payload = json.loads(as_json.text)
        assert payload["count"] == 1
        assert payload["meetings"][0]["id"] == 97763643886


def test_cli_transcript_text_save_and_json(make_host):
    http = FakeHttp(_routes(recording_detail_route("97763643886"), transcript_download_route()))
    host = make_host(http=http)
    with host:
        result = host.run_command("zoom transcript", ["97763643886", "--save", "cli/weekly.txt", "--format", "turns"])
        assert result.status == 0
        assert "Transcript: Weekly planning (meeting 97763643886)" in result.text
        assert "4 speaker turns, 5 cues, 3 speakers: John Doe, Jane Smith, Guest Speaker" in result.text
        assert "Saved turns transcript to" in result.text
        assert "John Doe: Good morning everyone, thanks for joining." in result.text
        saved = host.services.data_dir / "cli" / "weekly.txt"
        assert saved.is_file()
        assert saved.read_text(encoding="utf-8").startswith("[00:00:05] John Doe: Good morning everyone")

        as_json = host.run_command("zoom transcript", ["97763643886", "--json"])
        assert as_json.status == 0
        payload = json.loads(as_json.text)
        assert payload["turn_count"] == 4
        assert payload["cached"] is True
        assert payload["saved_to"] is None
    assert http.count("/rec/download/placeholder-vtt", "GET") == 1


def test_cli_errors_exit_nonzero_without_leaking_secrets(make_host):
    http = FakeHttp(
        _routes(
            ("GET", "/meetings/404404/recordings", json_response(fixture_json("error_404.json"), status=404)),
        )
    )
    host = make_host(http=http)
    with host:
        missing = host.run_command("zoom transcript", ["404404"])
        assert missing.status == 1
        assert "Zoom API error (HTTP 404)" in missing.text
        assert "Meeting does not exist" in missing.text
        assert TOKEN not in missing.text
        assert CREDS["EVA_ZOOM_CLIENT_SECRET"] not in missing.text

        bad_date = host.run_command("zoom recordings", ["--from-date", "not-a-date"])
        assert bad_date.status == 1
        assert "YYYY-MM-DD" in bad_date.text

        bad_limit = host.run_command("zoom recordings", ["--limit", "0"])
        assert bad_limit.status == 1
        assert "limit must be an integer between 1 and 300" in bad_limit.text

    unconfigured = make_host(secrets={}, http=FakeHttp())
    with unconfigured:
        result = unconfigured.run_command("zoom meetings", [])
        assert result.status == 1
        assert "EVA_ZOOM_ACCOUNT_ID" in result.text
        assert "EVA_ZOOM_CLIENT_SECRET" in result.text


def test_cli_transcript_policy_denied_exit_one(make_host, tmp_path):
    target = tmp_path / "denied.txt"
    policy = FakePolicy(denied_writes={str(target.resolve())})
    http = FakeHttp(_routes(recording_detail_route("97763643886"), transcript_download_route()))
    host = make_host(http=http, policy=policy)
    with host:
        result = host.run_command("zoom transcript", ["97763643886", "--save", str(target)])
        assert result.status == 1
        assert "denied" in result.text.lower()
        assert not target.exists()


def test_full_flow_never_exposes_token_or_secret(make_host):
    http = FakeHttp(
        _routes(
            meetings_route(),
            ("POST", "/users/me/meetings", json_response(fixture_json("meeting_create_response.json"), status=201)),
            recording_detail_route("97763643886"),
            transcript_download_route(),
        )
    )
    host = make_host(http=http)
    with host:
        outputs = [
            host.call_tool("zoom_meetings", {}),
            host.call_tool("zoom_meeting_create", {"topic": "Q1 Planning Meeting", "start_time": "2027-01-05T15:00:00Z"}),
            host.call_tool("zoom_transcript", {"meeting_id": 97763643886}),
            host.run_command("zoom meetings", []),
            host.run_command("zoom transcript", ["97763643886", "--json"]),
            host.run_command("zoom status", []),
        ]
        blob = json.dumps(outputs[0]) + json.dumps(outputs[1]) + json.dumps(outputs[2])
        for text in (blob, outputs[3].text, outputs[4].text, outputs[5].text):
            assert TOKEN not in text
            assert CREDS["EVA_ZOOM_CLIENT_SECRET"] not in text
            assert "authorization" not in text.lower()
        for path in host.services.data_dir.rglob("*"):
            if path.is_file():
                raw = path.read_bytes()
                assert TOKEN.encode() not in raw
                assert CREDS["EVA_ZOOM_CLIENT_SECRET"].encode() not in raw
