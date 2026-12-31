"""SDK tool declarations, TestHost calls and error isolation (no network)."""

from __future__ import annotations

import copy
import json
from urllib.parse import unquote, urlparse

import pytest

from hermes_sdk import OAuthError, ToolError
from hermes_sdk.testing import FakeOAuth, FakeServices, TestHost
from hermes_sdk.tools import ArgumentError

from conftest import PLUGIN_ID, SIGNED_IN, json_response


def _personal_event():
    return {
        "id": "personal-1",
        "etag": '"etag-1"',
        "status": "confirmed",
        "summary": "制作時間",
        "start": {"dateTime": "2026-10-09T09:00:00+09:00", "timeZone": "Asia/Tokyo"},
        "end": {"dateTime": "2026-10-09T12:00:00+09:00", "timeZone": "Asia/Tokyo"},
        "organizer": {"self": True},
        "extendedProperties": {"private": {"otherPrivate": "keep-me"}, "shared": {"otherShared": "keep-me-too"}},
    }


def _store_responder(store):
    """Fake calendar: GET returns a copy of the event, PATCH merges its body."""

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


# ── declarations ──────────────────────────────────────────────────────────────


def test_two_tools_in_the_calendar_agenda_toolset(plugin_module):
    tools = plugin_module.plugin.tools
    assert [t.name for t in tools] == ["calendar_agenda_list_today", "calendar_agenda_set_state"]
    assert {t.toolset for t in tools} == {"calendar_agenda"}
    assert {t.emoji for t in tools} == {"🗓️"}
    assert all(t.description.strip() for t in tools)


def test_set_state_schema_keeps_the_old_contract(plugin_module):
    tool = next(t for t in plugin_module.plugin.tools if t.name == "calendar_agenda_set_state")
    params = tool.schema["parameters"]
    assert set(params["required"]) == {"event_id", "outcome", "keep_slot"}
    assert params["properties"]["outcome"]["enum"] == ["done", "interrupted", "cancelled", "skipped"]
    assert params["properties"]["keep_slot"]["type"] == "boolean"
    actual_end = params["properties"]["actual_end"]
    assert actual_end.get("type") == ["string", "null"] or "anyOf" in actual_end


def test_list_today_takes_no_arguments(plugin_module):
    tool = next(t for t in plugin_module.plugin.tools if t.name == "calendar_agenda_list_today")
    assert tool.schema["parameters"]["properties"] == {}


def test_invalid_arguments_are_rejected_before_the_tool_runs(plugin_module):
    fake = FakeServices(oauth=FakeOAuth(SIGNED_IN, responder=_store_responder({"personal-1": _personal_event()})))
    host = TestHost(plugin_module.plugin, services=fake, plugin_id=PLUGIN_ID)
    try:
        with host:
            with pytest.raises(ArgumentError):
                host.call_tool("calendar_agenda_set_state", {"event_id": "personal-1", "outcome": "frozen", "keep_slot": True})
            with pytest.raises(ArgumentError):
                host.call_tool("calendar_agenda_set_state", {"event_id": "personal-1", "outcome": "done"})
            with pytest.raises(ArgumentError):
                host.call_tool("calendar_agenda_set_state", {"outcome": "done", "keep_slot": True})
    finally:
        host.dispose()


# ── list today ────────────────────────────────────────────────────────────────


def test_list_today_returns_agenda_through_oauth_service(plugin_module):
    event = _personal_event()
    cancelled = dict(event, id="cancelled", status="cancelled")

    def responder(**_kw):
        return json_response({"items": [event, cancelled]})

    fake = FakeServices(oauth=FakeOAuth(SIGNED_IN, responder=responder))
    host = TestHost(plugin_module.plugin, services=fake, plugin_id=PLUGIN_ID)
    try:
        with host:
            result = host.call_tool("calendar_agenda_list_today", {})
            assert result["date"]
            assert [item["id"] for item in result["events"]] == ["personal-1"]
            assert result["events"][0]["state"] == {"result": None, "keepSlot": None, "updatedAt": None}
            call = fake.oauth.requests[0]
            assert call["client"] == "google"
            assert call["method"] == "GET"
            assert call["url"].startswith("https://www.googleapis.com/calendar/v3/calendars/primary/events?")
            assert "Authorization" not in (call.get("headers") or {})
    finally:
        host.dispose()


# ── set state ─────────────────────────────────────────────────────────────────


def test_set_state_shortens_personal_event_and_verifies(plugin_module):
    store = {"personal-1": _personal_event()}
    fake = FakeServices(oauth=FakeOAuth(SIGNED_IN, responder=_store_responder(store)))
    host = TestHost(plugin_module.plugin, services=fake, plugin_id=PLUGIN_ID)
    try:
        with host:
            result = host.call_tool("calendar_agenda_set_state", {
                "event_id": "personal-1",
                "outcome": "done",
                "keep_slot": False,
                "actual_end": "2026-10-09T10:15:00+09:00",
            })
            assert result["verified"] is True
            assert result["calendarEndChanged"] is True
            assert result["originalEndSaved"] is True
            assert result["calendarEnd"] == "2026-10-09T10:15:00+09:00"
            updated = store["personal-1"]
            assert updated["end"]["dateTime"] == "2026-10-09T10:15:00+09:00"
            private = updated["extendedProperties"]["private"]
            assert private["hermesAgendaOutcome"] == "done"
            assert private["hermesAgendaKeepSlot"] == "false"
            assert json.loads(private["hermesAgendaOriginalEnd"]) == _personal_event()["end"]
            assert updated["extendedProperties"]["shared"] == {"otherShared": "keep-me-too"}

            patch = [r for r in fake.oauth.requests if r["method"] == "PATCH"][0]
            assert patch["client"] == "google"
            assert "sendUpdates=none" in patch["url"]
            assert patch["headers"]["If-Match"] == '"etag-1"'
            assert patch["headers"]["Content-Type"] == "application/json"
            assert "Authorization" not in patch["headers"]
    finally:
        host.dispose()


def test_set_state_guest_event_never_retimes(plugin_module):
    event = _personal_event()
    event["attendees"] = [{"email": "guest@example.test", "self": False}]
    store = {"personal-1": event}
    fake = FakeServices(oauth=FakeOAuth(SIGNED_IN, responder=_store_responder(store)))
    host = TestHost(plugin_module.plugin, services=fake, plugin_id=PLUGIN_ID)
    try:
        with host:
            result = host.call_tool("calendar_agenda_set_state", {
                "event_id": "personal-1",
                "outcome": "interrupted",
                "keep_slot": False,
                "actual_end": "2026-10-09T10:15:00+09:00",
            })
            assert result["calendarEndChanged"] is False
            assert result["timeChangeReason"] == "shared_or_not_owned"
            assert store["personal-1"]["end"] == event["end"]
            patch = [r for r in fake.oauth.requests if r["method"] == "PATCH"][0]
            assert "end" not in patch["json"]
            assert patch["json"]["extendedProperties"]["private"]["hermesAgendaOutcome"] == "interrupted"
    finally:
        host.dispose()


def test_set_state_cancelled_event_is_a_tool_error(plugin_module):
    store = {"gone": dict(_personal_event(), id="gone", status="cancelled")}
    fake = FakeServices(oauth=FakeOAuth(SIGNED_IN, responder=_store_responder(store)))
    host = TestHost(plugin_module.plugin, services=fake, plugin_id=PLUGIN_ID)
    try:
        with host:
            out = host.call_tool("calendar_agenda_set_state", {
                "event_id": "gone", "outcome": "done", "keep_slot": True,
            })
            assert isinstance(out, ToolError)
            assert "Cancelled" in out.message
    finally:
        host.dispose()


def test_set_state_extra_keys_are_ignored_like_the_old_tool(plugin_module):
    store = {"personal-1": _personal_event()}
    fake = FakeServices(oauth=FakeOAuth(SIGNED_IN, responder=_store_responder(store)))
    host = TestHost(plugin_module.plugin, services=fake, plugin_id=PLUGIN_ID)
    try:
        with host:
            out = host.call_tool("calendar_agenda_set_state", {
                "event_id": "personal-1", "outcome": "done", "keep_slot": True, "ignored": "x",
            })
            assert isinstance(out, dict) and out["verified"] is True
    finally:
        host.dispose()


# ── signed out and error isolation ────────────────────────────────────────────


def test_signed_out_tools_return_auth_error(plugin_module):
    def responder(**_kw):
        raise OAuthError("Not signed in", reason="sign_in_required")

    fake = FakeServices(oauth=FakeOAuth(None, responder=responder))
    host = TestHost(plugin_module.plugin, services=fake, plugin_id=PLUGIN_ID)
    try:
        with host:
            listed = host.call_tool("calendar_agenda_list_today", {})
            assert isinstance(listed, ToolError)
            assert "eva auth add calendar-agenda:google" in listed.message
            assert listed.details.get("reason") == "sign_in_required"

            updated = host.call_tool("calendar_agenda_set_state", {
                "event_id": "personal-1", "outcome": "done", "keep_slot": True,
            })
            assert isinstance(updated, ToolError)
            assert updated.details.get("reason") == "sign_in_required"
    finally:
        host.dispose()


def test_read_system_exit_becomes_a_tool_error(plugin_module, tools_module, monkeypatch):
    fake = FakeServices()
    try:
        services = fake.to_services()

        def exiting(**kwargs):
            raise SystemExit(1)

        monkeypatch.setattr(tools_module, "list_today_events", exiting)
        out = tools_module._handle_list_today(services)
        assert isinstance(out, ToolError)
        assert "Could not read Google Calendar" in out.message
    finally:
        fake.dispose()


def test_update_system_exit_does_not_claim_success(plugin_module, tools_module, monkeypatch):
    fake = FakeServices()
    try:
        services = fake.to_services()

        def exiting(**kwargs):
            raise SystemExit(1)

        monkeypatch.setattr(tools_module, "set_event_state", exiting)
        out = tools_module._handle_set_state(
            services, {"event_id": "offline", "outcome": "done", "keep_slot": True}
        )
        assert isinstance(out, ToolError)
        assert "no successful update is being claimed" in out.message
    finally:
        fake.dispose()


def test_keyboard_interrupt_remains_a_real_interrupt(plugin_module, tools_module, monkeypatch):
    fake = FakeServices()
    try:
        services = fake.to_services()

        def interrupted(**kwargs):
            raise KeyboardInterrupt()

        monkeypatch.setattr(tools_module, "list_today_events", interrupted)
        with pytest.raises(KeyboardInterrupt):
            tools_module._handle_list_today(services)

        monkeypatch.setattr(tools_module, "set_event_state", interrupted)
        with pytest.raises(KeyboardInterrupt):
            tools_module._handle_set_state(
                services, {"event_id": "x", "outcome": "done", "keep_slot": True}
            )
    finally:
        fake.dispose()


def test_value_error_is_returned_as_a_tool_error(plugin_module, tools_module):
    fake = FakeServices()
    try:
        services = fake.to_services()
        out = tools_module._handle_set_state(
            services, {"event_id": "", "outcome": "done", "keep_slot": True}
        )
        assert isinstance(out, ToolError)
        assert "event_id" in out.message
    finally:
        fake.dispose()


# ── CLI ───────────────────────────────────────────────────────────────────────


def test_cli_login_needs_credentials_then_signs_in_and_logs_out(plugin_module):
    fake = FakeServices()
    host = TestHost(plugin_module.plugin, services=fake, plugin_id=PLUGIN_ID)
    try:
        with host:
            missing = host.run_command("calendar-agenda", ["login"])
            assert missing.status == 1
            assert "Google Cloud" in missing.text

            login = host.run_command(
                "calendar-agenda",
                ["login", "--client-id", "cid", "--client-secret", "csecret"],
            )
            assert login.status == 0 and "signed in" in login.text
            assert fake.secrets.get("CALENDAR_AGENDA_GOOGLE_CLIENT_ID") == "cid"
            assert fake.secrets.get("CALENDAR_AGENDA_GOOGLE_CLIENT_SECRET") == "csecret"

            status = host.run_command("calendar-agenda", ["status"])
            assert "signed_in" in status.text
            logout = host.run_command("calendar-agenda", ["logout"])
            assert logout.text == "Logged out of Calendar Agenda."
            again = host.run_command("calendar-agenda", ["logout"])
            assert again.text == "No Calendar Agenda sign-in to remove."
    finally:
        host.dispose()
