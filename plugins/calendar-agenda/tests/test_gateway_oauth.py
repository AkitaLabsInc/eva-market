"""Gateway tests: Calendar traffic goes through Eva's OAuth service only."""

from __future__ import annotations

from datetime import datetime
from urllib.parse import parse_qs, urlparse
from zoneinfo import ZoneInfo

import pytest

from hermes_sdk import OAuthError
from hermes_sdk.testing import FakeOAuth, FakeServices

from conftest import ROOT, SIGNED_IN, json_response


def _with_oauth(responder):
    fake = FakeServices(oauth=FakeOAuth(SIGNED_IN, responder=responder))
    return fake


def test_listing_asks_eva_for_the_google_grant(agenda_module):
    fake = _with_oauth(lambda **_kw: json_response({"items": []}))
    try:
        gateway = agenda_module.CalendarGateway(services=fake.to_services())
        gateway.fetch_page(
            time_min="2026-10-09T00:00:00+09:00", time_max="2026-10-10T00:00:00+09:00"
        )
        assert len(fake.oauth.requests) == 1
        call = fake.oauth.requests[0]
        assert call["client"] == "google"
        assert call["method"] == "GET"
        parsed = urlparse(call["url"])
        assert f"{parsed.scheme}://{parsed.netloc}{parsed.path}" == (
            f"{agenda_module.API_ROOT}/calendars/primary/events"
        )
        query = parse_qs(parsed.query)
        assert query["timeMin"] == ["2026-10-09T00:00:00+09:00"]
        assert query["timeMax"] == ["2026-10-10T00:00:00+09:00"]
        assert query["singleEvents"] == ["true"]
        assert query["orderBy"] == ["startTime"]
        assert query["maxAttendees"] == ["200"]
        # The plugin sends no credential of its own.
        assert "Authorization" not in (call.get("headers") or {})
    finally:
        fake.dispose()


def test_page_token_is_forwarded(agenda_module):
    fake = _with_oauth(lambda **_kw: json_response({"items": []}))
    try:
        agenda_module.CalendarGateway(services=fake.to_services()).fetch_page(
            time_min="a", time_max="b", page_token="tok-2"
        )
        query = parse_qs(urlparse(fake.oauth.requests[0]["url"]).query)
        assert query["pageToken"] == ["tok-2"]
    finally:
        fake.dispose()


def test_event_ids_are_url_escaped(agenda_module):
    fake = _with_oauth(lambda **_kw: json_response({"id": "x"}))
    try:
        agenda_module.CalendarGateway(services=fake.to_services()).fetch("weird id/with?chars")
        assert fake.oauth.requests[0]["url"].endswith("/events/weird%20id%2Fwith%3Fchars")
    finally:
        fake.dispose()


def test_patch_is_etag_guarded_and_silent(agenda_module):
    fake = _with_oauth(lambda **_kw: json_response({"id": "e1", "etag": '"e2"'}))
    try:
        agenda_module.CalendarGateway(services=fake.to_services()).apply_patch(
            "e1",
            {"end": {"dateTime": "2026-10-09T10:15:00+09:00"}},
            etag='"etag-1"',
        )
        call = fake.oauth.requests[0]
        assert call["client"] == "google"
        assert call["method"] == "PATCH"
        assert parse_qs(urlparse(call["url"]).query)["sendUpdates"] == ["none"]
        assert call["headers"]["If-Match"] == '"etag-1"'
        assert call["headers"]["Content-Type"] == "application/json"
        assert call["json"] == {"end": {"dateTime": "2026-10-09T10:15:00+09:00"}}
        assert "Authorization" not in call["headers"]
    finally:
        fake.dispose()


def test_patch_without_etag_omits_the_guard_header(agenda_module):
    fake = _with_oauth(lambda **_kw: json_response({"id": "e1"}))
    try:
        agenda_module.CalendarGateway(services=fake.to_services()).apply_patch(
            "e1", {"extendedProperties": {}}
        )
        assert "If-Match" not in fake.oauth.requests[0]["headers"]
    finally:
        fake.dispose()


def test_http_error_status_becomes_upstream_error(agenda_module):
    fake = _with_oauth(
        lambda **_kw: json_response({"error": {"message": "Precondition Failed"}}, status=412)
    )
    try:
        gateway = agenda_module.CalendarGateway(services=fake.to_services())
        with pytest.raises(agenda_module.UpstreamError) as caught:
            gateway.fetch("e1")
        assert caught.value.status == 412
        assert "412" in str(caught.value)
    finally:
        fake.dispose()


def test_missing_sign_in_maps_to_needs_sign_in(agenda_module):
    def responder(**_kw):
        raise OAuthError("Not signed in to google", reason="sign_in_required")

    fake = _with_oauth(responder)
    try:
        gateway = agenda_module.CalendarGateway(services=fake.to_services())
        with pytest.raises(agenda_module.NeedsSignIn) as caught:
            gateway.fetch("e1")
        assert "eva auth add calendar-agenda:google" in str(caught.value)
    finally:
        fake.dispose()


def test_other_oauth_errors_propagate(agenda_module):
    def responder(**_kw):
        raise OAuthError("The request failed", reason="failed")

    fake = _with_oauth(responder)
    try:
        gateway = agenda_module.CalendarGateway(services=fake.to_services())
        with pytest.raises(OAuthError):
            gateway.fetch("e1")
    finally:
        fake.dispose()


def test_transient_read_failure_is_retried_once(agenda_module):
    attempts = {"n": 0}

    def responder(**_kw):
        attempts["n"] += 1
        if attempts["n"] == 1:
            raise OAuthError("The request failed (ConnectError)", reason="failed")
        return json_response({"items": []})

    fake = _with_oauth(responder)
    try:
        result = agenda_module.load_agenda(
            services=fake.to_services(),
            now=datetime(2026, 10, 9, 10, tzinfo=ZoneInfo("Asia/Tokyo")),
        )
        assert result["date"] == "2026-10-09"
        assert len(fake.oauth.requests) == 2
    finally:
        fake.dispose()


def test_missing_sign_in_is_not_retried(agenda_module):
    def responder(**_kw):
        raise OAuthError("Not signed in", reason="sign_in_required")

    fake = _with_oauth(responder)
    try:
        with pytest.raises(agenda_module.NeedsSignIn):
            agenda_module.load_agenda(services=fake.to_services())
        assert len(fake.oauth.requests) == 1
    finally:
        fake.dispose()


def test_core_module_has_no_borrowed_credential_paths():
    source = (ROOT / "agenda.py").read_text(encoding="utf-8")
    for forbidden in (
        "hermes_cli",
        "credentialed_provider_request",
        "google_token",
        "google_api",
        "build_service",
        "hermes_constants",
        "_PROFILE_HOME",
        "oauth2.googleapis.com",
    ):
        assert forbidden not in source, forbidden


def test_manifest_declares_oauth_client_and_variables():
    manifest = (ROOT / "plugin.yaml").read_text(encoding="utf-8")
    for expected in (
        "name: calendar-agenda",
        "version: 0.2.1",
        "author: Akita Labs",
        "homepage: https://github.com/AkitaLabsInc/eva-market/tree/main/plugins/calendar-agenda",
        'requires_hermes: ">=1.1.0"',
        "oauth:",
        "id: google",
        "https://www.googleapis.com/auth/calendar.events",
        "client_id_env: CALENDAR_AGENDA_GOOGLE_CLIENT_ID",
        "client_secret_env: CALENDAR_AGENDA_GOOGLE_CLIENT_SECRET",
        "CALENDAR_AGENDA_GOOGLE_CLIENT_ID",
        "CALENDAR_AGENDA_GOOGLE_CLIENT_SECRET",
        "www.googleapis.com",
        "access_type: offline",
        "prompt: consent",
    ):
        assert expected in manifest, f"manifest is missing {expected!r}"
    assert ("adapted" + " from") not in manifest.lower()
