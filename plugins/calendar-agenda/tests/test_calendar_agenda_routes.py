"""API route tests: the old dashboard routes now run as SDK http_route handlers."""

from __future__ import annotations

import copy
import json
from urllib.parse import unquote, urlparse

import pytest

from hermes_sdk import OAuthError
from hermes_sdk.platform import RouteRequest
from hermes_sdk.testing import FakeOAuth, FakeServices

from conftest import PLUGIN_ID, SIGNED_IN, json_response

TODAY_PATH = "/today"
STATE_PATH = "/events/{event_id}/state"


def _personal_event():
    return {
        "id": "personal-1",
        "etag": '"etag-1"',
        "status": "confirmed",
        "summary": "制作時間",
        "start": {"dateTime": "2026-10-09T09:00:00+09:00", "timeZone": "Asia/Tokyo"},
        "end": {"dateTime": "2026-10-09T12:00:00+09:00", "timeZone": "Asia/Tokyo"},
        "organizer": {"self": True},
        "extendedProperties": {"private": {}, "shared": {"keep": "yes"}},
    }


def _store_responder(store):
    def responder(client, method, url, json=None, content=None, headers=None, timeout=30.0):
        event_id = unquote(urlparse(url).path.rsplit("/", 1)[-1])
        if event_id not in store:
            return json_response({"error": {"message": "Not Found"}}, status=404)
        if method == "GET":
            return json_response(copy.deepcopy(store[event_id]))
        if method == "PATCH":
            store[event_id].update(copy.deepcopy(json))
            return json_response(copy.deepcopy(store[event_id]))
        raise AssertionError(f"unexpected request: {method} {url}")

    return responder


def _endpoint(plugin_module, method, path):
    for endpoint in plugin_module.plugin.endpoints:
        if getattr(endpoint, "method", None) == method and getattr(endpoint, "path", None) == path:
            return endpoint.callback
    raise AssertionError(f"no {method} {path} endpoint declared")


def test_routes_are_declared_as_sdk_http_routes(plugin_module):
    declared = {
        (getattr(endpoint, "method", None), getattr(endpoint, "path", None))
        for endpoint in plugin_module.plugin.endpoints
    }
    assert {("GET", TODAY_PATH), ("PATCH", STATE_PATH)} <= declared


def test_today_route_returns_json_agenda(plugin_module):
    event = _personal_event()
    cancelled = dict(event, id="cancelled", status="cancelled")
    fake = FakeServices(oauth=FakeOAuth(SIGNED_IN, responder=lambda **_kw: json_response({"items": [event, cancelled]})))
    try:
        callback = _endpoint(plugin_module, "GET", TODAY_PATH)
        request = RouteRequest("GET", "/plugins/calendar-agenda/today", {}, {}, b"", "")
        response = callback(fake.to_services(), request)

        assert response.status == 200
        assert response.content_type == "application/json"
        payload = json.loads(response.body)
        assert [item["id"] for item in payload["events"]] == ["personal-1"]
        call = fake.oauth.requests[0]
        assert call["client"] == "google"
        assert call["method"] == "GET"
    finally:
        fake.dispose()


def test_today_route_read_failure_is_a_local_503(plugin_module):
    def responder(**_kw):
        raise OAuthError("internal detail that must not leak", reason="refused")

    fake = FakeServices(oauth=FakeOAuth(SIGNED_IN, responder=responder))
    try:
        callback = _endpoint(plugin_module, "GET", TODAY_PATH)
        response = callback(
            fake.to_services(),
            RouteRequest("GET", "/plugins/calendar-agenda/today", {}, {}, b"", ""),
        )
        assert response.status == 503
        payload = json.loads(response.body)
        assert payload == {"detail": "Google Calendar is temporarily unavailable"}
        assert "internal detail" not in response.body
    finally:
        fake.dispose()


def test_today_route_isolates_system_exit(plugin_module, monkeypatch):
    def exiting(**kwargs):
        raise SystemExit(1)

    monkeypatch.setattr(plugin_module._service, "list_today_events", exiting)
    fake = FakeServices()
    try:
        callback = _endpoint(plugin_module, "GET", TODAY_PATH)
        response = callback(
            fake.to_services(),
            RouteRequest("GET", "/plugins/calendar-agenda/today", {}, {}, b"", ""),
        )
        assert response.status == 503
        assert json.loads(response.body) == {"detail": "Google Calendar is temporarily unavailable"}
    finally:
        fake.dispose()


def test_today_route_does_not_swallow_keyboard_interrupt(plugin_module, monkeypatch):
    def interrupted(**kwargs):
        raise KeyboardInterrupt()

    monkeypatch.setattr(plugin_module._service, "list_today_events", interrupted)
    fake = FakeServices()
    try:
        callback = _endpoint(plugin_module, "GET", TODAY_PATH)
        with pytest.raises(KeyboardInterrupt):
            callback(
                fake.to_services(),
                RouteRequest("GET", "/plugins/calendar-agenda/today", {}, {}, b"", ""),
            )
    finally:
        fake.dispose()


def test_update_route_patches_state_and_verifies(plugin_module):
    store = {"personal-1": _personal_event()}
    fake = FakeServices(oauth=FakeOAuth(SIGNED_IN, responder=_store_responder(store)))
    try:
        callback = _endpoint(plugin_module, "PATCH", STATE_PATH)
        body = json.dumps({
            "outcome": "done", "keep_slot": False, "actual_end": "2026-10-09T10:15:00+09:00",
        }).encode()
        response = callback(
            fake.to_services(),
            RouteRequest(
                "PATCH",
                "/plugins/calendar-agenda/events/personal-1/state",
                {"event_id": "personal-1"},
                {},
                body,
                "application/json",
            ),
        )
        assert response.status == 200
        payload = json.loads(response.body)
        assert payload["verified"] is True
        assert payload["calendarEndChanged"] is True
        assert store["personal-1"]["end"]["dateTime"] == "2026-10-09T10:15:00+09:00"
        patch = [r for r in fake.oauth.requests if r["method"] == "PATCH"][0]
        assert "sendUpdates=none" in patch["url"]
        assert patch["headers"]["If-Match"] == '"etag-1"'
    finally:
        fake.dispose()


def test_update_route_rejects_invalid_bodies_without_calling_google(plugin_module):
    fake = FakeServices(oauth=FakeOAuth(SIGNED_IN, responder=_store_responder({})))
    try:
        callback = _endpoint(plugin_module, "PATCH", STATE_PATH)
        for body in (
            b"not-json",
            json.dumps({"outcome": "frozen", "keep_slot": True}).encode(),
            json.dumps({"outcome": "done"}).encode(),
        ):
            response = callback(
                fake.to_services(),
                RouteRequest(
                    "PATCH",
                    "/plugins/calendar-agenda/events/personal-1/state",
                    {"event_id": "personal-1"},
                    {},
                    body,
                    "application/json",
                ),
            )
            assert response.status == 422
            assert "detail" in json.loads(response.body)
        assert fake.oauth.requests == []
    finally:
        fake.dispose()


def test_update_route_value_error_becomes_400(plugin_module, monkeypatch):
    def invalid(**kwargs):
        raise ValueError("Cancelled Google Calendar events cannot receive agenda state")

    monkeypatch.setattr(plugin_module._service, "set_event_state", invalid)
    fake = FakeServices()
    try:
        callback = _endpoint(plugin_module, "PATCH", STATE_PATH)
        body = json.dumps({"outcome": "done", "keep_slot": True}).encode()
        response = callback(
            fake.to_services(),
            RouteRequest(
                "PATCH",
                "/plugins/calendar-agenda/events/offline/state",
                {"event_id": "offline"},
                {},
                body,
                "application/json",
            ),
        )
        assert response.status == 400
        assert json.loads(response.body) == {
            "detail": "Cancelled Google Calendar events cannot receive agenda state"
        }
    finally:
        fake.dispose()


def test_update_route_isolates_system_exit(plugin_module, monkeypatch):
    def exiting(**kwargs):
        raise SystemExit(1)

    monkeypatch.setattr(plugin_module._service, "set_event_state", exiting)
    fake = FakeServices()
    try:
        callback = _endpoint(plugin_module, "PATCH", STATE_PATH)
        body = json.dumps({"outcome": "done", "keep_slot": True}).encode()
        response = callback(
            fake.to_services(),
            RouteRequest(
                "PATCH",
                "/plugins/calendar-agenda/events/offline/state",
                {"event_id": "offline"},
                {},
                body,
                "application/json",
            ),
        )
        assert response.status == 503
        assert json.loads(response.body) == {"detail": "Calendar state update failed"}
    finally:
        fake.dispose()
