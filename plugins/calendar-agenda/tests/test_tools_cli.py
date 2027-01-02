"""Tool declarations, TestHost invocation, error isolation, and the CLI."""

from __future__ import annotations

import copy
import json
from urllib.parse import unquote, urlparse

import pytest

from hermes_sdk import OAuthError, ToolError
from hermes_sdk.testing import FakeOAuth, FakeServices, TestHost
from hermes_sdk.tools import ArgumentError

from conftest import PLUGIN_ID, SIGNED_IN, json_response


def solo_event():
    return {
        "id": "evt-1",
        "etag": '"etag-1"',
        "status": "confirmed",
        "summary": "Deep work",
        "start": {"dateTime": "2026-10-09T09:00:00+09:00", "timeZone": "Asia/Tokyo"},
        "end": {"dateTime": "2026-10-09T12:00:00+09:00", "timeZone": "Asia/Tokyo"},
        "organizer": {"self": True},
        "extendedProperties": {
            "private": {"unrelatedPrivate": "keep-me"},
            "shared": {"unrelatedShared": "keep-me-too"},
        },
    }


def store_responder(store):
    """Fake Calendar behind the OAuth seam: GET reads, PATCH merges the body."""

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


def _host(plugin_module, responder):
    fake = FakeServices(oauth=FakeOAuth(SIGNED_IN, responder=responder))
    return fake, TestHost(plugin_module.plugin, services=fake, plugin_id=PLUGIN_ID)


# ── declarations ──────────────────────────────────────────────────────────────


def test_two_tools_live_in_the_calendar_agenda_toolset(plugin_module):
    tools = plugin_module.plugin.tools
    assert [t.name for t in tools] == [
        "calendar_agenda_list_today",
        "calendar_agenda_set_state",
    ]
    assert {t.toolset for t in tools} == {"calendar_agenda"}
    assert {t.emoji for t in tools} == {"🗓️"}
    assert all(t.description.strip() for t in tools)


def test_set_state_schema_matches_the_public_contract(plugin_module):
    tool = next(t for t in plugin_module.plugin.tools if t.name == "calendar_agenda_set_state")
    params = tool.schema["parameters"]
    assert set(params["required"]) == {"event_id", "outcome", "keep_slot"}
    assert params["properties"]["outcome"]["enum"] == [
        "done", "interrupted", "cancelled", "skipped",
    ]
    assert params["properties"]["keep_slot"]["type"] == "boolean"
    assert params["properties"]["event_id"]["type"] == "string"
    actual_end = params["properties"]["actual_end"]
    assert actual_end.get("type") == ["string", "null"] or "anyOf" in actual_end


def test_list_today_declares_no_arguments(plugin_module):
    tool = next(t for t in plugin_module.plugin.tools if t.name == "calendar_agenda_list_today")
    assert tool.schema["parameters"]["properties"] == {}


def test_invalid_tool_arguments_are_rejected_by_the_schema(plugin_module):
    fake, host = _host(plugin_module, store_responder({"evt-1": solo_event()}))
    try:
        with host:
            with pytest.raises(ArgumentError):
                host.call_tool(
                    "calendar_agenda_set_state",
                    {"event_id": "evt-1", "outcome": "frozen", "keep_slot": True},
                )
            with pytest.raises(ArgumentError):
                host.call_tool(
                    "calendar_agenda_set_state",
                    {"event_id": "evt-1", "outcome": "done"},
                )
            with pytest.raises(ArgumentError):
                host.call_tool(
                    "calendar_agenda_set_state",
                    {"outcome": "done", "keep_slot": True},
                )
    finally:
        host.dispose()


# ── list today ────────────────────────────────────────────────────────────────


def test_list_today_tool_reads_through_oauth(plugin_module):
    event = solo_event()
    dropped = dict(event, id="gone", status="cancelled")

    def responder(**_kw):
        return json_response({"items": [event, dropped]})

    fake, host = _host(plugin_module, responder)
    try:
        with host:
            result = host.call_tool("calendar_agenda_list_today", {})
            assert result["date"]
            assert [row["id"] for row in result["events"]] == ["evt-1"]
            assert result["events"][0]["state"] == {
                "result": None, "keepSlot": None, "updatedAt": None,
            }
            call = fake.oauth.requests[0]
            assert call["client"] == "google"
            assert call["method"] == "GET"
            assert call["url"].startswith(
                "https://www.googleapis.com/calendar/v3/calendars/primary/events?"
            )
            assert "Authorization" not in (call.get("headers") or {})
    finally:
        host.dispose()


# ── set state ─────────────────────────────────────────────────────────────────


def test_set_state_tool_shortens_solo_event_and_verifies(plugin_module):
    store = {"evt-1": solo_event()}
    fake, host = _host(plugin_module, store_responder(store))
    try:
        with host:
            result = host.call_tool("calendar_agenda_set_state", {
                "event_id": "evt-1",
                "outcome": "done",
                "keep_slot": False,
                "actual_end": "2026-10-09T10:15:00+09:00",
            })
            assert result["verified"] is True
            assert result["calendarEndChanged"] is True
            assert result["originalEndSaved"] is True
            assert result["calendarEnd"] == "2026-10-09T10:15:00+09:00"
            updated = store["evt-1"]
            assert updated["end"]["dateTime"] == "2026-10-09T10:15:00+09:00"
            private = updated["extendedProperties"]["private"]
            assert private["evaAgendaOutcome"] == "done"
            assert private["evaAgendaKeepSlot"] == "false"
            assert json.loads(private["evaAgendaOriginalEnd"]) == solo_event()["end"]
            assert updated["extendedProperties"]["shared"] == {
                "unrelatedShared": "keep-me-too"
            }

            patch = [r for r in fake.oauth.requests if r["method"] == "PATCH"][0]
            assert patch["client"] == "google"
            assert "sendUpdates=none" in patch["url"]
            assert patch["headers"]["If-Match"] == '"etag-1"'
            assert patch["headers"]["Content-Type"] == "application/json"
            assert "Authorization" not in patch["headers"]
    finally:
        host.dispose()


def test_set_state_tool_never_retimes_guest_events(plugin_module):
    event = solo_event()
    event["attendees"] = [{"email": "guest@example.test", "self": False}]
    store = {"evt-1": event}
    fake, host = _host(plugin_module, store_responder(store))
    try:
        with host:
            result = host.call_tool("calendar_agenda_set_state", {
                "event_id": "evt-1",
                "outcome": "interrupted",
                "keep_slot": False,
                "actual_end": "2026-10-09T10:15:00+09:00",
            })
            assert result["calendarEndChanged"] is False
            assert result["timeChangeReason"] == "shared_or_not_owned"
            assert store["evt-1"]["end"] == event["end"]
            patch = [r for r in fake.oauth.requests if r["method"] == "PATCH"][0]
            assert "end" not in patch["json"]
            assert (
                patch["json"]["extendedProperties"]["private"]["evaAgendaOutcome"]
                == "interrupted"
            )
    finally:
        host.dispose()


def test_set_state_tool_cancelled_event_is_an_error_value(plugin_module):
    store = {"gone": dict(solo_event(), id="gone", status="cancelled")}
    fake, host = _host(plugin_module, store_responder(store))
    try:
        with host:
            out = host.call_tool("calendar_agenda_set_state", {
                "event_id": "gone", "outcome": "done", "keep_slot": True,
            })
            assert isinstance(out, ToolError)
            assert "Cancelled" in out.message
    finally:
        host.dispose()


def test_set_state_tool_ignores_extra_arguments(plugin_module):
    store = {"evt-1": solo_event()}
    fake, host = _host(plugin_module, store_responder(store))
    try:
        with host:
            out = host.call_tool("calendar_agenda_set_state", {
                "event_id": "evt-1", "outcome": "done", "keep_slot": True,
                "ignored": "x",
            })
            assert isinstance(out, dict) and out["verified"] is True
    finally:
        host.dispose()


# ── signed out and error isolation ────────────────────────────────────────────


def test_signed_out_tools_return_auth_errors(plugin_module):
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
                "event_id": "evt-1", "outcome": "done", "keep_slot": True,
            })
            assert isinstance(updated, ToolError)
            assert updated.details.get("reason") == "sign_in_required"
    finally:
        host.dispose()


def test_read_system_exit_becomes_a_tool_error(handlers_module, monkeypatch):
    fake = FakeServices()
    try:
        def exiting(**kwargs):
            raise SystemExit(1)

        monkeypatch.setattr(handlers_module, "load_agenda", exiting)
        out = handlers_module.today(fake.to_services())
        assert isinstance(out, ToolError)
        assert "Could not read Google Calendar" in out.message
    finally:
        fake.dispose()


def test_update_system_exit_does_not_claim_success(handlers_module, monkeypatch):
    fake = FakeServices()
    try:
        def exiting(**kwargs):
            raise SystemExit(1)

        monkeypatch.setattr(handlers_module, "write_state", exiting)
        out = handlers_module.record_state(
            fake.to_services(),
            {"event_id": "offline", "outcome": "done", "keep_slot": True},
        )
        assert isinstance(out, ToolError)
        assert "no successful update is being claimed" in out.message
    finally:
        fake.dispose()


def test_keyboard_interrupt_still_propagates(handlers_module, monkeypatch):
    fake = FakeServices()
    try:
        def interrupted(**kwargs):
            raise KeyboardInterrupt()

        monkeypatch.setattr(handlers_module, "load_agenda", interrupted)
        with pytest.raises(KeyboardInterrupt):
            handlers_module.today(fake.to_services())

        monkeypatch.setattr(handlers_module, "write_state", interrupted)
        with pytest.raises(KeyboardInterrupt):
            handlers_module.record_state(
                fake.to_services(),
                {"event_id": "x", "outcome": "done", "keep_slot": True},
            )
    finally:
        fake.dispose()


def test_value_errors_come_back_as_tool_errors(handlers_module):
    fake = FakeServices()
    try:
        out = handlers_module.record_state(
            fake.to_services(),
            {"event_id": "", "outcome": "done", "keep_slot": True},
        )
        assert isinstance(out, ToolError)
        assert "event_id" in out.message
    finally:
        fake.dispose()


# ── CLI ───────────────────────────────────────────────────────────────────────


def test_cli_login_status_logout_round_trip(plugin_module):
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
