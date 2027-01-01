"""Offline service-level tests for Zoom meetings, recordings, transcripts and reports."""

from __future__ import annotations

import json

import pytest
from conftest import (
    CLOCK,
    CREDS,
    TOKEN,
    FakeHttp,
    FakePolicy,
    fixture_json,
    fixture_text,
    empty_response,
    json_response,
    meetings_route,
    participants_route,
    recording_detail_route,
    recordings_route,
    redirect_response,
    text_response,
    token_route,
    transcript_download_route,
)
from conftest import load_submodule as _plugin_submodule


def _zoom_error():
    return _plugin_submodule("errors").ZoomError


def _routes(*extra):
    return [token_route(), *extra]


# ── meetings -----------------------------------------------------------------


def test_meetings_defaults_timezone_formatting_and_cache(build_service):
    service, http, _, _ = build_service(_routes(meetings_route()))
    result = service.meetings()
    assert result["type"] == "upcoming"
    assert result["timezone"] == "UTC"
    assert result["count"] == 3
    assert result["total_records"] == 3
    assert result["has_more"] is False
    assert result["next_page_token"] is None
    assert result["cached"] is False
    assert result["fetched_at"] == "2027-01-01T12:00:00Z"
    assert result["source"] == "Zoom API v2 (/users/me/meetings)"

    first = result["meetings"][0]
    assert first["id"] == 97763643886
    assert first["uuid"] == "aDYlohsHRtCd4ii1uC2+hA=="
    assert first["topic"] == "Weekly planning"
    assert first["type"] == 2 and first["type_name"] == "scheduled"
    assert first["start_time"] == "2027-01-05T15:00:00Z"
    assert first["start_time_local"] == "2027-01-05T15:00:00+00:00"
    assert first["timezone"] == "America/New_York"
    assert first["duration_minutes"] == 60
    assert first["agenda"] == "Review the week ahead"
    assert first["created_at"] == "2026-12-28T10:00:00Z"
    assert first["join_url"].startswith("https://us02web.zoom.us/j/97763643886")
    assert result["meetings"][1]["type_name"] == "recurring_fixed_time"

    api_requests = [r for r in http.requests if r["path"] == "/v2/users/me/meetings"]
    assert len(api_requests) == 1
    assert api_requests[0]["params"] == {"type": "upcoming", "page_size": "25"}

    second = service.meetings()
    assert second["cached"] is True
    assert second["fetched_at"] == "2027-01-01T12:00:00Z"
    assert http.count("/users/me/meetings", "GET") == 1
    assert http.count("zoom.us/oauth/token", "POST") == 1

    # Raw response is cached; a different display timezone re-formats without refetching.
    tokyo = service.meetings(timezone="Asia/Tokyo")
    assert tokyo["cached"] is True
    assert tokyo["timezone"] == "Asia/Tokyo"
    assert tokyo["meetings"][0]["start_time_local"] == "2027-01-06T00:00:00+09:00"
    assert tokyo["meetings"][2]["start_time_local"] == "2027-01-08T08:00:00+09:00"
    assert http.count("/users/me/meetings", "GET") == 1


def test_meetings_type_validation_and_timezone_errors(build_service):
    service, http, _, _ = build_service(_routes(meetings_route()))
    ZoomError = _zoom_error()
    for tool_type, expected in (
        ("scheduled", "scheduled"),
        ("live", "live"),
        ("previous", "previous_meetings"),
        ("upcoming_meetings", "upcoming_meetings"),
    ):
        service.meetings(type=tool_type, limit=5)
        last = [r for r in http.requests if r["path"] == "/v2/users/me/meetings"][-1]
        assert last["params"]["type"] == expected
        assert last["params"]["page_size"] == "5"

    before = len(http.requests)
    with pytest.raises(ZoomError) as excinfo:
        service.meetings(type="whenever")
    assert excinfo.value.reason == "invalid_arguments"
    assert "type must be one of" in str(excinfo.value)
    for bad_limit in (0, 301, True):
        with pytest.raises(ZoomError) as excinfo:
            service.meetings(limit=bad_limit)
        assert excinfo.value.reason == "invalid_arguments"
    with pytest.raises(ZoomError) as excinfo:
        service.meetings(timezone="Mars/Olympus_Mons")
    assert excinfo.value.reason == "invalid_arguments"
    assert "Unknown timezone" in str(excinfo.value)
    assert len(http.requests) == before


def test_meetings_pagination_and_limit(build_service):
    # First page for page_size 3: return the 2-meeting page with a next token, then page 2.
    routes = _routes(
        (
            "GET",
            "/users/me/meetings",
            lambda record: json_response(
                fixture_json("meetings_list_page1.json" if not record["params"].get("next_page_token") else "meetings_list_page2.json")
            ),
        )
    )
    service, http, _, _ = build_service(routes)
    result = service.meetings(limit=3)
    assert result["count"] == 3
    assert result["total_records"] == 3
    assert result["has_more"] is False
    assert [m["topic"] for m in result["meetings"]] == ["Weekly planning", "Design review", "Vendor sync"]
    requests = [r for r in http.requests if r["path"] == "/v2/users/me/meetings"]
    assert len(requests) == 2
    assert requests[0]["params"] == {"type": "upcoming", "page_size": "3"}
    assert requests[1]["params"]["next_page_token"] == "next-page-token-2"

    # limit smaller than the page: stop early and expose the next token.
    service2, http2, _, _ = build_service(routes)
    result2 = service2.meetings(limit=2)
    assert result2["count"] == 2
    assert result2["has_more"] is True
    assert result2["next_page_token"] == "next-page-token-2"
    assert len([r for r in http2.requests if r["path"] == "/v2/users/me/meetings"]) == 1


def test_create_meeting_body_and_response(build_service):
    routes = _routes(
        ("POST", "/users/me/meetings", json_response(fixture_json("meeting_create_response.json"), status=201))
    )
    service, http, _, _ = build_service(routes)
    result = service.create_meeting(
        topic="  Q1 Planning Meeting  ",
        start_time="2027-01-05T10:00:00",
        timezone="America/New_York",
        duration=60,
        agenda="Discuss Q1 goals and milestones",
        waiting_room=True,
        join_before_host=False,
        mute_upon_entry=True,
        auto_recording="cloud",
    )
    post = [r for r in http.requests if r["method"] == "POST" and r["path"] == "/v2/users/me/meetings"][0]
    assert post["json"] == {
        "topic": "Q1 Planning Meeting",
        "type": 2,
        "start_time": "2027-01-05T15:00:00Z",
        "duration": 60,
        "timezone": "America/New_York",
        "agenda": "Discuss Q1 goals and milestones",
        "settings": {
            "waiting_room": True,
            "join_before_host": False,
            "mute_upon_entry": True,
            "auto_recording": "cloud",
        },
    }
    assert post["headers"]["authorization"] == f"Bearer {TOKEN}"
    assert result["created"] is True
    assert result["id"] == 93123456789
    assert result["uuid"] == "xyzAbC1234=="
    assert result["join_url"] == "https://zoom.us/j/93123456789?pwd=placeholder"
    assert result["password"] == "***"
    assert result["start_time"] == "2027-01-05T15:00:00Z"
    assert result["start_time_local"] == "2027-01-05T10:00:00-05:00"
    assert result["duration_minutes"] == 60
    assert result["settings"]["waiting_room"] is True
    assert result["settings"]["join_before_host"] is False
    assert result["settings"]["host_video"] is True
    assert result["fetched_at"] == "2027-01-01T12:00:00Z"
    assert "start_url" not in result
    assert "start_url" in result["note"]
    serialized = json.dumps(result)
    assert "zak=" not in serialized and "placeholder-host-token" not in serialized


def test_create_meeting_aware_start_time_default_timezone_setting(build_service):
    routes = _routes(
        ("POST", "/users/me/meetings", json_response(fixture_json("meeting_create_response.json"), status=201))
    )
    service, http, _, _ = build_service(routes, settings={"default_timezone": "Europe/London"})
    result = service.create_meeting(
        topic="Offset start",
        start_time="2027-01-05T10:00:00-05:00",
        duration=30,
    )
    post = [r for r in http.requests if r["method"] == "POST" and r["path"] == "/v2/users/me/meetings"][0]
    assert post["json"]["start_time"] == "2027-01-05T15:00:00Z"
    assert post["json"]["timezone"] == "Europe/London"
    assert "settings" not in post["json"]  # no settings supplied
    assert result["start_time_local"] == "2027-01-05T15:00:00+00:00"


def test_create_meeting_validates_inputs_before_http(build_service):
    service, http, _, _ = build_service(_routes())
    ZoomError = _zoom_error()
    cases = [
        {"topic": "  ", "start_time": "2027-01-05T10:00:00Z"},
        {"topic": "x", "start_time": "not-a-date"},
        {"topic": "x", "start_time": ""},
        {"topic": "x", "start_time": "2027-01-05T10:00:00Z", "duration": 0},
        {"topic": "x", "start_time": "2027-01-05T10:00:00Z", "duration": 1441},
        {"topic": "x", "start_time": "2027-01-05T10:00:00Z", "duration": True},
        {"topic": "x", "start_time": "2027-01-05T10:00:00Z", "timezone": "Nowhere/City"},
        {"topic": "x", "start_time": "2027-01-05T10:00:00Z", "auto_recording": "sometimes"},
        {"topic": "x", "start_time": "2027-01-05T10:00:00Z", "waiting_room": "yes"},
        {"topic": "x" * 301, "start_time": "2027-01-05T10:00:00Z"},
    ]
    for kwargs in cases:
        with pytest.raises(ZoomError) as excinfo:
            service.create_meeting(**kwargs)
        assert excinfo.value.reason == "invalid_arguments"
    assert http.requests == []


def test_create_and_delete_meeting_invalidate_meetings_cache(build_service):
    routes = _routes(
        meetings_route(),
        ("POST", "/users/me/meetings", json_response(fixture_json("meeting_create_response.json"), status=201)),
        ("DELETE", "/meetings/97763643886", empty_response(204)),
    )
    service, http, _, _ = build_service(routes)
    first = service.meetings()
    assert first["cached"] is False
    service.create_meeting(topic="Q1 Planning Meeting", start_time="2027-01-05T15:00:00Z")
    after_create = service.meetings()
    assert after_create["cached"] is False
    assert http.count("/users/me/meetings", "GET") == 2

    deleted = service.delete_meeting(meeting_id=97763643886)
    assert deleted["deleted"] is True
    assert deleted["meeting_id"] == 97763643886
    assert "204" in deleted["note"]
    after_delete = service.meetings()
    assert after_delete["cached"] is False
    assert http.count("/users/me/meetings", "GET") == 3
    delete_request = [r for r in http.requests if r["method"] == "DELETE"][0]
    assert delete_request["path"] == "/v2/meetings/97763643886"


def test_update_meeting_patch_body_changes_and_uuid_path(build_service):
    routes = _routes(
        ("PATCH", "/meetings/97763643886", empty_response(204)),
        ("PATCH", "/meetings/aDYlohsHRtCd4ii1uC2%252BhA%253D%253D", empty_response(204)),
        ("PATCH", "/meetings/98765432101", empty_response(204)),
    )
    service, http, _, _ = build_service(routes)
    result = service.update_meeting(
        meeting_id=97763643886, topic="New topic", duration=90, waiting_room=False
    )
    assert result["updated"] is True
    assert result["meeting_id"] == 97763643886
    assert result["changes"] == ["topic", "duration", "settings.waiting_room"]
    patch = [r for r in http.requests if r["method"] == "PATCH" and r["path"].endswith("/97763643886")][0]
    assert patch["json"] == {
        "topic": "New topic",
        "duration": 90,
        "settings": {"waiting_room": False},
    }

    uuid_result = service.update_meeting(
        meeting_id="aDYlohsHRtCd4ii1uC2+hA==",
        start_time="2027-02-01T10:00:00",
        timezone="Europe/London",
    )
    assert uuid_result["changes"] == ["start_time", "timezone"]
    uuid_patch = [r for r in http.requests if r["method"] == "PATCH" and "%252B" in r["path"]][0]
    assert uuid_patch["path"] == "/v2/meetings/aDYlohsHRtCd4ii1uC2%252BhA%253D%253D"
    assert uuid_patch["json"] == {"start_time": "2027-02-01T10:00:00Z", "timezone": "Europe/London"}

    tz_only = service.update_meeting(meeting_id=98765432101, timezone="Asia/Tokyo", agenda="")
    assert tz_only["changes"] == ["timezone", "agenda"]
    tz_patch = [r for r in http.requests if r["method"] == "PATCH" and r["path"].endswith("/98765432101")][0]
    assert tz_patch["json"] == {"timezone": "Asia/Tokyo", "agenda": ""}


def test_update_and_delete_meeting_errors(build_service):
    routes = _routes(
        ("PATCH", "/meetings/404404", json_response(fixture_json("error_404.json"), status=404)),
        ("DELETE", "/meetings/404404", json_response(fixture_json("error_404.json"), status=404)),
    )
    service, http, _, _ = build_service(routes)
    ZoomError = _zoom_error()
    with pytest.raises(ZoomError) as excinfo:
        service.update_meeting(meeting_id=123)
    assert excinfo.value.reason == "invalid_arguments"
    assert "No changes" in str(excinfo.value)
    with pytest.raises(ZoomError) as excinfo:
        service.update_meeting(meeting_id=123, duration=0)
    assert excinfo.value.reason == "invalid_arguments"
    with pytest.raises(ZoomError) as excinfo:
        service.update_meeting(meeting_id="  ", topic="x")
    assert excinfo.value.reason == "invalid_arguments"
    with pytest.raises(ZoomError) as excinfo:
        service.delete_meeting(meeting_id="")
    assert excinfo.value.reason == "invalid_arguments"
    assert [r for r in http.requests if r["method"] in ("PATCH", "DELETE")] == []

    with pytest.raises(ZoomError) as excinfo:
        service.update_meeting(meeting_id=404404, topic="x")
    assert excinfo.value.reason == "not_found" and excinfo.value.status == 404
    with pytest.raises(ZoomError) as excinfo:
        service.delete_meeting(meeting_id=404404)
    assert excinfo.value.reason == "not_found" and excinfo.value.status == 404


# ── recordings ---------------------------------------------------------------


def test_recordings_default_range_files_and_transcript_status(build_service):
    service, http, _, _ = build_service(_routes(recordings_route()))
    result = service.recordings()
    assert result["from"] == "2026-12-02"
    assert result["to"] == "2027-01-01"
    assert result["count"] == 2 and result["total_records"] == 2
    assert result["has_more"] is False
    assert result["cached"] is False
    assert result["source"] == "Zoom API v2 (/users/me/recordings)"
    requests = [r for r in http.requests if r["path"] == "/v2/users/me/recordings"]
    assert requests[0]["params"] == {
        "from": "2026-12-02",
        "to": "2027-01-01",
        "page_size": "25",
    }

    first = result["meetings"][0]
    assert first["id"] == 97763643886
    assert first["topic"] == "Weekly planning"
    assert first["start_time"] == "2026-12-15T15:00:00Z"
    assert first["start_time_local"] == "2026-12-15T15:00:00+00:00"
    assert first["duration_minutes"] == 45
    assert first["total_size_bytes"] == 58981218
    assert first["recording_count"] == 4
    assert first["transcript_status"] == "available"
    assert len(first["files"]) == 4
    transcript = first["files"][0]
    assert transcript["id"] == "rec-file-vtt-1"
    assert transcript["file_type"] == "TRANSCRIPT"
    assert transcript["file_extension"] == "VTT"
    assert transcript["recording_type"] == "audio_transcript"
    assert transcript["status"] == "completed"
    assert transcript["file_size_bytes"] == 1288
    assert transcript["is_transcript"] is True
    assert transcript["download_url"] == "https://us02web.zoom.us/rec/download/placeholder-vtt"
    mp4 = first["files"][1]
    assert mp4["file_type"] == "MP4"
    assert mp4["file_size_bytes"] == 57936118
    assert mp4["size_mb"] == 55.25
    assert mp4["is_transcript"] is False

    second = result["meetings"][1]
    assert second["topic"] == "Vendor sync"
    assert second["transcript_status"] == "unavailable"

    cached = service.recordings()
    assert cached["cached"] is True
    assert http.count("/users/me/recordings", "GET") == 1


def test_recordings_range_validation_and_lookback_setting(build_service):
    service, http, _, _ = build_service(
        _routes(recordings_route()), settings={"recording_lookback_days": 7}
    )
    result = service.recordings()
    assert result["from"] == "2026-12-25" and result["to"] == "2027-01-01"
    explicit = service.recordings(from_date="2026-12-10", to_date="2026-12-20", limit=5)
    assert explicit["from"] == "2026-12-10" and explicit["to"] == "2026-12-20"
    last = [r for r in http.requests if r["path"] == "/v2/users/me/recordings"][-1]
    assert last["params"] == {"from": "2026-12-10", "to": "2026-12-20", "page_size": "5"}

    ZoomError = _zoom_error()
    before = len(http.requests)
    with pytest.raises(ZoomError) as excinfo:
        service.recordings(from_date="2026-11-30", to_date="2027-01-01")
    assert excinfo.value.reason == "invalid_arguments"
    assert "31 days" in str(excinfo.value)
    with pytest.raises(ZoomError) as excinfo:
        service.recordings(from_date="2026-12-20", to_date="2026-12-10")
    assert excinfo.value.reason == "invalid_arguments"
    assert "must not be after" in str(excinfo.value)
    for bad in ("2026-12-1", "2026-12-01T00:00:00Z", "yesterday"):
        with pytest.raises(ZoomError) as excinfo:
            service.recordings(from_date=bad)
        assert excinfo.value.reason == "invalid_arguments"
    with pytest.raises(ZoomError) as excinfo:
        service.recordings(limit=0)
    assert excinfo.value.reason == "invalid_arguments"
    assert len(http.requests) == before

    # Exactly 31 days is allowed.
    boundary = service.recordings(from_date="2026-12-01", to_date="2027-01-01")
    assert boundary["from"] == "2026-12-01" and boundary["to"] == "2027-01-01"


def test_recordings_processing_transcript_status(build_service):
    payload = json_response(fixture_json("recordings_list_processing.json"))
    service, _, _, _ = build_service(_routes(("GET", "/users/me/recordings", payload)))
    result = service.recordings(from_date="2026-12-31", to_date="2027-01-01")
    meeting = result["meetings"][0]
    assert meeting["transcript_status"] == "processing"
    files = {item["id"]: item for item in meeting["files"]}
    assert files["rec-file-vtt-processing"]["is_transcript"] is True
    assert files["rec-file-vtt-processing"]["status"] == "processing"
    assert files["rec-file-mp4-processing"]["is_transcript"] is False


# ── transcripts --------------------------------------------------------------


def _transcript_routes(detail_fixture="recording_detail.json", meeting_id="97763643886"):
    return _routes(recording_detail_route(meeting_id, detail_fixture), transcript_download_route())


def test_transcript_parses_saves_formats_and_caches(build_service):
    service, http, fake_services, _ = build_service(_transcript_routes())
    result = service.transcript(97763643886)
    assert result["meeting_id"] == 97763643886
    assert result["meeting_uuid"] == "aDYlohsHRtCd4ii1uC2+hA=="
    assert result["topic"] == "Weekly planning"
    assert result["recording_file_id"] == "rec-file-vtt-1"
    assert result["file_type"] == "TRANSCRIPT" and result["file_extension"] == "VTT"
    assert result["cue_count"] == 5 and result["turn_count"] == 4
    assert result["speaker_count"] == 3
    assert result["speakers"] == ["John Doe", "Jane Smith", "Guest Speaker"]
    assert result["duration_seconds"] == 27.0
    assert result["turns"][0]["text"].startswith("Good morning everyone")
    assert result["text"].startswith("John Doe: Good morning everyone")
    assert "Guest Speaker: One quick note" in result["text"]
    assert result["plain_text"].split("\n")[0] == (
        "Good morning everyone, thanks for joining. Let's start with the weekly priorities."
    )
    assert result["char_count"] == len(result["text"])
    assert result["cached"] is False
    assert result["saved_to"] is None
    assert result["fetched_at"] == "2027-01-01T12:00:00Z"
    assert http.count("/rec/download/placeholder-vtt", "GET") == 1
    download = [r for r in http.requests if "/rec/download/placeholder-vtt" in r["url"]][0]
    assert download["headers"]["authorization"] == f"Bearer {TOKEN}"

    cached = service.transcript(97763643886)
    assert cached["cached"] is True
    assert cached["recording_cached"] is True
    assert http.count("/rec/download/placeholder-vtt", "GET") == 1
    assert http.count("/meetings/97763643886/recordings", "GET") == 1

    data_dir = fake_services.data_dir
    relative = service.transcript(97763643886, save_path="out/transcript.txt")
    expected_path = (data_dir / "out" / "transcript.txt").resolve()
    assert relative["saved_to"] == str(expected_path)
    assert relative["saved_format"] == "text"
    assert relative["saved_chars"] == len(result["text"])
    assert expected_path.read_text(encoding="utf-8") == result["text"]

    turns = service.transcript(97763643886, save_path="out/turns.txt", save_format="turns")
    turns_text = (data_dir / "out" / "turns.txt").read_text(encoding="utf-8")
    assert turns["saved_to"].endswith("out/turns.txt")
    assert turns_text.startswith("[00:00:05] John Doe: Good morning everyone")
    assert "[00:00:22] Guest Speaker: One quick note" in turns_text

    raw = service.transcript(97763643886, save_path="out/raw.vtt", save_format="vtt")
    assert raw["saved_to"].endswith("out/raw.vtt")
    assert (data_dir / "out" / "raw.vtt").read_text(encoding="utf-8") == fixture_text("transcript.vtt")
    assert http.count("/rec/download/placeholder-vtt", "GET") == 1


def test_transcript_follows_zoom_download_redirect(build_service):
    routes = _routes(
        recording_detail_route("97763643886"),
        ("GET", "us02web.zoom.us/rec/download/placeholder-vtt", redirect_response("https://ssrweb.zoom.us/rec/download/signed-vtt?sig=abc")),
        ("GET", "ssrweb.zoom.us/rec/download/signed-vtt", text_response(fixture_text("transcript.vtt"), content_type="text/vtt")),
    )
    service, http, _, _ = build_service(routes)
    result = service.transcript(97763643886)
    assert result["turn_count"] == 4
    downloads = [r for r in http.requests if r["path"].startswith("/rec/download/")]
    assert [r["url"] for r in downloads] == [
        "https://us02web.zoom.us/rec/download/placeholder-vtt",
        "https://ssrweb.zoom.us/rec/download/signed-vtt?sig=abc",
    ]
    assert all(r["headers"]["authorization"] == f"Bearer {TOKEN}" for r in downloads)


def test_transcript_recording_id_selection_and_errors(build_service):
    service, http, _, _ = build_service(_transcript_routes())
    ZoomError = _zoom_error()
    selected = service.transcript(97763643886, recording_id="rec-file-vtt-1")
    assert selected["recording_file_id"] == "rec-file-vtt-1"
    with pytest.raises(ZoomError) as excinfo:
        service.transcript(97763643886, recording_id="rec-file-mp4-1")
    assert excinfo.value.reason == "invalid_arguments"
    assert "not a transcript file" in str(excinfo.value)
    with pytest.raises(ZoomError) as excinfo:
        service.transcript(97763643886, recording_id="does-not-exist")
    assert excinfo.value.reason == "invalid_arguments"
    assert "No transcript file" in str(excinfo.value)
    with pytest.raises(ZoomError) as excinfo:
        service.transcript("  ")
    assert excinfo.value.reason == "invalid_arguments"


def test_transcript_missing_processing_and_no_download_url(build_service):
    ZoomError = _zoom_error()

    service, http, _, _ = build_service(_routes(recording_detail_route("97763643887", "recording_detail_no_transcript.json")))
    with pytest.raises(ZoomError) as excinfo:
        service.transcript(97763643887)
    assert excinfo.value.reason == "no_transcript"
    assert "no transcript file" in str(excinfo.value)
    assert http.count("/rec/download/") == 0

    service, http, _, _ = build_service(_routes(recording_detail_route("90000000001", "recording_detail_processing.json")))
    with pytest.raises(ZoomError) as excinfo:
        service.transcript(90000000001)
    assert excinfo.value.reason == "transcript_not_ready"
    assert "processing" in str(excinfo.value)
    assert http.count("/rec/download/") == 0

    service, http, _, _ = build_service(_routes(recording_detail_route("97763643888", "recording_detail_missing_url.json")))
    with pytest.raises(ZoomError) as excinfo:
        service.transcript(97763643888)
    assert excinfo.value.reason == "no_download_url"
    assert "on-premise" in str(excinfo.value).lower()
    assert http.count("/rec/download/") == 0


def test_transcript_rejects_non_vtt_and_empty_vtt(build_service):
    ZoomError = _zoom_error()
    for body, content_type in (
        ("<html><body>Please sign in</body></html>", "text/html"),
        ('{"code": 124, "message": "Invalid access token."}', "application/json"),
        ("WEBVTT\n\n", "text/vtt"),
    ):
        routes = _routes(
            recording_detail_route("97763643886"),
            ("GET", "/rec/download/placeholder-vtt", text_response(body, content_type=content_type)),
        )
        service, http, _, _ = build_service(routes)
        with pytest.raises(ZoomError) as excinfo:
            service.transcript(97763643886)
        assert excinfo.value.reason == "invalid_transcript"
        assert http.count("/rec/download/placeholder-vtt", "GET") == 1


def test_transcript_save_policy_absolute_path_and_escape_checks(build_service, tmp_path):
    service, http, fake_services, _ = build_service(_transcript_routes())
    ZoomError = _zoom_error()

    absolute = tmp_path / "exports" / "meeting.txt"
    saved = service.transcript(97763643886, save_path=str(absolute))
    assert saved["saved_to"] == str(absolute.resolve())
    assert absolute.read_text(encoding="utf-8") == saved["text"]

    with pytest.raises(ZoomError) as excinfo:
        service.transcript(97763643886, save_path="../escape.txt")
    assert excinfo.value.reason == "invalid_arguments"
    assert "relative save_path" in str(excinfo.value)
    assert not (fake_services.data_dir.parent / "escape.txt").exists()

    cache_path = fake_services.data_dir / "cache.json"
    with pytest.raises(ZoomError) as excinfo:
        service.transcript(97763643886, save_path=str(cache_path))
    assert excinfo.value.reason == "invalid_arguments"
    assert "cache file" in str(excinfo.value)

    directory = tmp_path / "a_directory"
    directory.mkdir()
    with pytest.raises(ZoomError) as excinfo:
        service.transcript(97763643886, save_path=str(directory))
    assert excinfo.value.reason == "invalid_arguments"
    assert "directory" in str(excinfo.value)

    with pytest.raises(ZoomError) as excinfo:
        service.transcript(97763643886, save_path="x.txt", save_format="pdf")
    assert excinfo.value.reason == "invalid_arguments"
    assert "save_format" in str(excinfo.value)

    blocker = tmp_path / "blocker"
    blocker.write_text("file, not a directory", encoding="utf-8")
    with pytest.raises(ZoomError) as excinfo:
        service.transcript(97763643886, save_path=str(blocker / "sub" / "x.txt"))
    assert excinfo.value.reason == "write_failed"

    # Denied by host policy: no file is written and the refusal is named.
    denied_target = tmp_path / "denied.txt"
    denied_service, _, _, _ = build_service(
        _transcript_routes(), policy=FakePolicy(denied_writes={str(denied_target.resolve())})
    )
    with pytest.raises(ZoomError) as excinfo:
        denied_service.transcript(97763643886, save_path=str(denied_target))
    assert excinfo.value.reason == "policy_denied"
    assert "denied" in str(excinfo.value).lower()
    assert not denied_target.exists()


# ── participants -------------------------------------------------------------


def test_participants_report_normalization_uuid_and_cache(build_service):
    service, http, _, _ = build_service(_routes(participants_route()))
    result = service.participants(97763643886)
    assert result["meeting_id"] == 97763643886
    assert result["count"] == 3 and result["total_records"] == 3
    assert result["has_more"] is False
    assert result["cached"] is False
    assert "two participants" in result["note"]
    first = result["participants"][0]
    assert first == {
        "name": "John Doe",
        "email": "john@example.com",
        "user_id": "27423744",
        "participant_id": "DYHrdpjrS3uaOf7dPkkg8w",
        "registrant_id": None,
        "join_time": "2026-12-15T15:00:02Z",
        "leave_time": "2026-12-15T15:44:50Z",
        "duration_seconds": 2688,
        "status": "in_meeting",
    }
    guest = result["participants"][1]
    assert guest["name"] == "Guest Viewer"
    assert guest["email"] is None and guest["user_id"] is None and guest["participant_id"] is None
    request = [r for r in http.requests if r["path"].startswith("/v2/report/meetings/")][0]
    assert request["path"] == "/v2/report/meetings/97763643886/participants"
    assert request["params"] == {"page_size": "100"}

    cached = service.participants(97763643886)
    assert cached["cached"] is True
    assert http.count("/report/meetings/", "GET") == 1

    uuid_result = service.participants("aDYlohsHRtCd4ii1uC2+hA==")
    uuid_request = [r for r in http.requests if "%252B" in r["path"]][0]
    assert uuid_request["path"] == "/v2/report/meetings/aDYlohsHRtCd4ii1uC2%252BhA%253D%253D/participants"
    assert uuid_result["meeting_id"] == "aDYlohsHRtCd4ii1uC2+hA=="


def test_participants_pagination_and_errors(build_service):
    routes = _routes(
        (
            "GET",
            "/report/meetings/",
            lambda record: json_response(
                fixture_json("participants_page1.json" if not record["params"].get("next_page_token") else "participants_page2.json")
            ),
        )
    )
    service, http, _, _ = build_service(routes)
    result = service.participants(97763643886, limit=3)
    assert result["count"] == 3
    assert [p["name"] for p in result["participants"]] == ["John Doe", "Jane Smith", "Guest Viewer"]
    assert result["has_more"] is False
    requests = [r for r in http.requests if r["path"].startswith("/v2/report/meetings/")]
    assert requests[0]["params"] == {"page_size": "3"}
    assert requests[1]["params"] == {"page_size": "3", "next_page_token": "participants-page-2"}

    service2, http2, _, _ = build_service(routes)
    truncated = service2.participants(97763643886, limit=2)
    assert truncated["count"] == 2
    assert truncated["has_more"] is True
    assert truncated["next_page_token"] == "participants-page-2"
    assert len([r for r in http2.requests if r["path"].startswith("/v2/report/meetings/")]) == 1

    ZoomError = _zoom_error()
    missing_service, _, _, _ = build_service(
        _routes(("GET", "/report/meetings/", json_response(fixture_json("error_404.json"), status=404)))
    )
    with pytest.raises(ZoomError) as excinfo:
        missing_service.participants(97763643886)
    assert excinfo.value.reason == "not_found"
    assert "participant report" in str(excinfo.value)
    assert "fewer than two participants" in str(excinfo.value)

    with pytest.raises(ZoomError) as excinfo:
        service.participants("  ")
    assert excinfo.value.reason == "invalid_arguments"
    with pytest.raises(ZoomError) as excinfo:
        service.participants(123, limit=301)
    assert excinfo.value.reason == "invalid_arguments"


# ── status, cache policy, token handling -------------------------------------


def test_status_reports_config_without_network(build_service):
    service, http, _, _ = build_service(_routes(meetings_route()), secrets={})
    status = service.status()
    assert status["configured"] is False
    assert status["missing_env"] == ["EVA_ZOOM_ACCOUNT_ID", "EVA_ZOOM_CLIENT_ID", "EVA_ZOOM_CLIENT_SECRET"]
    assert status["token_cached"] is False
    assert status["cache_file"].endswith("cache.json")
    assert status["default_timezone"] == "UTC"
    assert status["settings"]["recording_lookback_days"] == 30
    assert http.requests == []

    configured, http2, fake_services, _ = build_service(_routes(meetings_route()))
    before = configured.status()
    assert before["configured"] is True and before["token_cached"] is False
    configured.meetings()
    after = configured.status()
    assert after["token_cached"] is True
    assert 3500 <= after["token_expires_in_seconds"] <= 3599
    assert after["scope"].startswith("meeting:read:admin")
    serialized = json.dumps(after)
    assert TOKEN not in serialized
    assert CREDS["EVA_ZOOM_CLIENT_SECRET"] not in serialized


def test_token_reused_across_service_instances_and_not_written_to_disk(build_service):
    service, http, fake_services, _ = build_service(_routes(meetings_route()))
    result = service.meetings()
    # A second ZoomService over the same services reuses the in-memory token provider.
    zoom_service_cls = _plugin_submodule("service").ZoomService
    second_service = zoom_service_cls(
        fake_services.to_services(), clock=lambda: CLOCK, sleep=lambda _: None
    )
    second_service.meetings()
    assert http.count("zoom.us/oauth/token", "POST") == 1
    assert http.count("/users/me/meetings", "GET") == 1  # second call served from cache too

    serialized = json.dumps(result)
    assert TOKEN not in serialized
    assert CREDS["EVA_ZOOM_CLIENT_SECRET"] not in serialized
    for path in fake_services.data_dir.rglob("*"):
        if path.is_file():
            raw = path.read_bytes()
            assert TOKEN.encode() not in raw
            assert CREDS["EVA_ZOOM_CLIENT_SECRET"].encode() not in raw


def test_unconfigured_service_raises_clear_error_and_no_http(build_service):
    service, http, _, _ = build_service(_routes(meetings_route()), secrets={})
    ZoomError = _zoom_error()
    for call in (
        lambda: service.meetings(),
        lambda: service.create_meeting(topic="Hi", start_time="2027-01-05T10:00:00Z"),
        lambda: service.delete_meeting(meeting_id=123),
        lambda: service.recordings(),
        lambda: service.transcript(123),
        lambda: service.participants(123),
    ):
        with pytest.raises(ZoomError) as excinfo:
            call()
        assert excinfo.value.reason == "not_configured"
        message = str(excinfo.value)
        for name in ("EVA_ZOOM_ACCOUNT_ID", "EVA_ZOOM_CLIENT_ID", "EVA_ZOOM_CLIENT_SECRET"):
            assert name in message
        assert "marketplace.zoom.us" in message
    assert http.requests == []


def test_zero_ttls_disable_cache_and_retry_setting_limits_attempts(build_service):
    service, http, fake_services, _ = build_service(
        _routes(meetings_route()),
        settings={
            "meetings_cache_ttl_seconds": 0,
            "recordings_cache_ttl_seconds": 0,
            "transcript_cache_ttl_seconds": 0,
        },
    )
    service.meetings()
    second = service.meetings()
    assert second["cached"] is False
    assert http.count("/users/me/meetings", "GET") == 2
    assert not (fake_services.data_dir / "cache.json").exists()

    rate_limited = _routes(
        (
            "GET",
            "/users/me/meetings",
            json_response(fixture_json("error_429.json"), status=429, headers={"Retry-After": "1"}),
        )
    )
    service_no_retry, http_no_retry, _, sleeps = build_service(
        rate_limited, settings={"max_retries": 0}
    )
    ZoomError = _zoom_error()
    with pytest.raises(ZoomError) as excinfo:
        service_no_retry.meetings()
    assert excinfo.value.reason == "rate_limited"
    assert sleeps == []
    assert http_no_retry.count("/users/me/meetings", "GET") == 1

    # Deterministic sequence: first 429 with Retry-After, then a successful list.
    sequence = [json_response(fixture_json("error_429.json"), status=429, headers={"Retry-After": "1"}), json_response(fixture_json("meetings_list.json"))]

    def responder(_record):
        return sequence.pop(0)

    service_retry, http_retry, _, sleeps_retry = build_service(
        _routes(("GET", "/users/me/meetings", responder))
    )
    ok = service_retry.meetings()
    assert ok["count"] == 3
    assert sleeps_retry == [1.0]
    assert http_retry.count("/users/me/meetings", "GET") == 2


def test_policy_blocked_api_host_fails_before_any_http(build_service):
    service, http, _, _ = build_service(
        _routes(meetings_route()), policy=FakePolicy(blocked_hosts={"api.zoom.us"})
    )
    ZoomError = _zoom_error()
    with pytest.raises(ZoomError) as excinfo:
        service.meetings()
    assert excinfo.value.reason == "policy_denied"
    assert "api.zoom.us" in str(excinfo.value)
    assert http.requests == []
