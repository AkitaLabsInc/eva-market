"""Adapter tests: Calendar reads and writes go through Eva's OAuth service only."""

from __future__ import annotations

from contextlib import contextmanager
from urllib.parse import parse_qs, urlparse

import pytest

from hermes_sdk import OAuthError
from hermes_sdk.testing import FakeOAuth, FakeServices

from conftest import ROOT, SIGNED_IN, json_response


@contextmanager
def _oauth_services(responder=None):
    fake = FakeServices(oauth=FakeOAuth(SIGNED_IN, responder=responder))
    try:
        yield fake
    finally:
        fake.dispose()


def test_list_events_asks_eva_for_the_google_grant(service_module):
    def responder(**_kw):
        return json_response({"items": []})

    with _oauth_services(responder) as fake:
        client = service_module.CalendarClient(services=fake.to_services())
        client.list_events(time_min="2026-10-09T00:00:00+09:00", time_max="2026-10-10T00:00:00+09:00")

        assert len(fake.oauth.requests) == 1
        call = fake.oauth.requests[0]
        assert call["client"] == "google"
        assert call["method"] == "GET"
        parsed = urlparse(call["url"])
        assert f"{parsed.scheme}://{parsed.netloc}{parsed.path}" == (
            f"{service_module.CALENDAR_BASE_URL}/calendars/primary/events"
        )
        query = parse_qs(parsed.query)
        assert query["timeMin"] == ["2026-10-09T00:00:00+09:00"]
        assert query["timeMax"] == ["2026-10-10T00:00:00+09:00"]
        assert query["singleEvents"] == ["true"]
        assert query["orderBy"] == ["startTime"]
        assert query["maxAttendees"] == ["200"]
        # The plugin never carries a token of its own.
        assert "Authorization" not in (call.get("headers") or {})


def test_pagination_token_is_forwarded(service_module):
    with _oauth_services(lambda **_kw: json_response({"items": []})) as fake:
        client = service_module.CalendarClient(services=fake.to_services())
        client.list_events(time_min="a", time_max="b", page_token="p2")
        assert parse_qs(urlparse(fake.oauth.requests[0]["url"]).query)["pageToken"] == ["p2"]


def test_event_ids_are_url_escaped(service_module):
    with _oauth_services(lambda **_kw: json_response({"id": "x"})) as fake:
        client = service_module.CalendarClient(services=fake.to_services())
        client.get_event("weird id/with?chars")
        assert fake.oauth.requests[0]["url"].endswith("/events/weird%20id%2Fwith%3Fchars")


def test_patch_sends_if_match_and_send_updates(service_module):
    with _oauth_services(lambda **_kw: json_response({"id": "e1", "etag": '"e2"'})) as fake:
        client = service_module.CalendarClient(services=fake.to_services())
        client.patch_event("e1", {"end": {"dateTime": "2026-10-09T10:15:00+09:00"}}, etag='"etag-1"')

        call = fake.oauth.requests[0]
        assert call["client"] == "google"
        assert call["method"] == "PATCH"
        assert parse_qs(urlparse(call["url"]).query)["sendUpdates"] == ["none"]
        assert call["headers"]["If-Match"] == '"etag-1"'
        assert call["json"] == {"end": {"dateTime": "2026-10-09T10:15:00+09:00"}}


def test_patch_without_etag_omits_if_match(service_module):
    with _oauth_services(lambda **_kw: json_response({"id": "e1"})) as fake:
        service_module.CalendarClient(services=fake.to_services()).patch_event("e1", {"extendedProperties": {}})
        assert "If-Match" not in fake.oauth.requests[0]["headers"]


def test_http_error_status_raises_calendar_error(service_module):
    with _oauth_services(lambda **_kw: json_response({"error": {"message": "Precondition Failed"}}, status=412)) as fake:
        client = service_module.CalendarClient(services=fake.to_services())
        with pytest.raises(service_module.CalendarAPIError) as caught:
            client.get_event("e1")
        assert caught.value.status == 412
        assert "412" in str(caught.value)


def test_signed_out_oauth_error_maps_to_auth_required(service_module):
    def responder(**_kw):
        raise OAuthError("Not signed in to google for plugin 'calendar-agenda'", reason="sign_in_required")

    with _oauth_services(responder) as fake:
        client = service_module.CalendarClient(services=fake.to_services())
        with pytest.raises(service_module.ProviderSignedOut) as caught:
            client.get_event("e1")
        assert "eva auth add calendar-agenda:google" in str(caught.value)


def test_other_oauth_errors_propagate(service_module):
    def responder(**_kw):
        raise OAuthError("The request failed", reason="failed")

    with _oauth_services(responder) as fake:
        client = service_module.CalendarClient(services=fake.to_services())
        with pytest.raises(OAuthError):
            client.get_event("e1")


def test_list_today_retries_one_transient_failure(service_module):
    from datetime import datetime
    from zoneinfo import ZoneInfo

    calls = {"n": 0}

    def responder(**_kw):
        calls["n"] += 1
        if calls["n"] == 1:
            raise OAuthError("The request failed (ConnectError)", reason="failed")
        return json_response({"items": []})

    with _oauth_services(responder) as fake:
        result = service_module.list_today_events(
            services=fake.to_services(), now=datetime(2026, 10, 9, 10, tzinfo=ZoneInfo("Asia/Tokyo"))
        )
        assert result["date"] == "2026-10-09"
        assert len(fake.oauth.requests) == 2


def test_list_today_does_not_retry_a_missing_sign_in(service_module):
    def responder(**_kw):
        raise OAuthError("Not signed in", reason="sign_in_required")

    with _oauth_services(responder) as fake:
        with pytest.raises(service_module.ProviderSignedOut):
            service_module.list_today_events(services=fake.to_services())
        assert len(fake.oauth.requests) == 1


def test_service_never_imports_eva_internals_or_reads_credentials():
    source = (ROOT / "calendar_agenda_service.py").read_text(encoding="utf-8")
    for forbidden in (
        "hermes_cli", "credentialed_provider_request", "google_token", "google_api",
        "build_service", "hermes_constants", "_PROFILE_HOME", "oauth2.googleapis.com",
    ):
        assert forbidden not in source, f"{forbidden} would re-introduce a private or borrowed-credential path"


def test_manifest_declares_the_oauth_client_and_its_variables():
    manifest = (ROOT / "plugin.yaml").read_text(encoding="utf-8")
    for expected in (
        "name: calendar-agenda",
        "version: 0.2.0",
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
    assert ">=0.21.5" not in manifest
