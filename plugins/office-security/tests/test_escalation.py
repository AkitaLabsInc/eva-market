"""Escalation plans, panic, confirm tokens and the voice-gateway request (never dials)."""

from __future__ import annotations

import copy
import re

import pytest

from conftest import MON_0900, NOW, SITE, import_site
from hermes_sdk import ToolError

TOKEN_RE = re.compile(r"^[0-9A-F]{8}$")


def test_plan_fields_call_tree_timings_and_script(loaded, fake_http):
    plan = loaded.call_tool("office_escalate_plan", {"kind": "intrusion", "location": "Server Room", "now": NOW})
    assert plan["service"] == "police" and plan["number"] == "911"
    assert plan["kind"] == "intrusion" and plan["at"] == NOW and plan["panic"] is False
    assert plan["site"] == {"name": "Harbour House", "address": "12 Quay Street, Testville"}
    assert TOKEN_RE.match(plan["confirm_token"])
    assert plan["confirm_token_expires_at"] == "2027-01-04T09:10:00Z" and plan["token_ttl_seconds"] == 600
    assert plan["human_confirmation_required"] is True and plan["plugin_dials"] is False
    assert [kh["name"] for kh in plan["keyholders"]] == ["Kathy Keyholder", "Karl Keyholder"]
    assert plan["keyholders"][0]["phone"] == "+1-555-0101" and plan["keyholders"][0]["alt_phone"] == "+1-555-0191"
    assert plan["timers"] == {"keyholder_ack_seconds": 30, "next_keyholder_seconds": 45, "authority_call_seconds": 60}
    steps = plan["steps"]
    assert [(s["at_seconds"], s["action"], s["target"]) for s in steps] == [
        (0, "call_keyholder", "Kathy Keyholder"),
        (30, "call_keyholder", "Karl Keyholder"),
        (135, "call_emergency", "police"),
    ]
    assert steps[-1]["number"] == "911" and "never dials" in steps[-1]["note"]
    assert "Harbour House, 12 Quay Street, Testville" in plan["script"]
    assert "intrusion at Server Room" in plan["script"]
    assert "never dials" in plan["instructions"]
    assert fake_http.requests == []
    assert loaded.call_tool("office_events", {"kind": "escalation_plan"})["count"] == 1


def test_plan_kind_to_service_mapping_uses_country_dial_plan(make_host, tmp_path):
    config = copy.deepcopy(SITE)
    config["site"]["country"] = "GB"
    host = make_host()
    import_site(host, tmp_path, config)
    medical = host.call_tool("office_escalate_plan", {"kind": "injury", "now": NOW})
    assert medical["service"] == "medical" and medical["number"] == "999"
    fire = host.call_tool("office_escalate_plan", {"kind": "fire", "now": NOW})
    assert fire["service"] == "fire" and fire["number"] == "999"
    other = host.call_tool("office_escalate_plan", {"kind": "suspicious_package", "now": NOW})
    assert other["service"] == "emergency" and other["number"] == "999"


def test_plan_from_an_incident_uses_its_details(loaded):
    loaded.call_tool("office_incident", {
        "action": "open", "kind": "theft", "title": "Laptop missing", "location": "Lobby",
        "description": "Laptop taken from the reception desk.", "now": MON_0900,
    })
    plan = loaded.call_tool("office_escalate_plan", {"incident_id": "INC-0001", "now": NOW})
    assert plan["incident_id"] == "INC-0001" and plan["kind"] == "theft"
    assert plan["service"] == "police" and plan["number"] == "911"
    assert plan["location"] == "Lobby"
    assert "theft at Lobby" in plan["script"]
    assert "Laptop taken from the reception desk." in plan["script"]
    assert "Incident reference INC-0001." in plan["script"]


def test_plan_errors(loaded):
    missing = loaded.call_tool("office_escalate_plan", {"now": NOW})
    assert isinstance(missing, ToolError) and missing.details["reason"] == "invalid_input"
    unknown = loaded.call_tool("office_escalate_plan", {"incident_id": "INC-404", "now": NOW})
    assert isinstance(unknown, ToolError) and unknown.details["reason"] == "unknown_incident"


def test_confirm_rejects_bad_token_and_missing_confirmer(loaded):
    loaded.call_tool("office_escalate_plan", {"kind": "duress", "now": NOW})
    bad = loaded.call_tool("office_confirm_authority_call", {
        "token": "DEADBEEF", "confirmed_by": "Alice Example", "now": NOW,
    })
    assert isinstance(bad, ToolError) and bad.details["reason"] == "invalid_token"
    blank_token = loaded.call_tool("office_confirm_authority_call", {
        "token": "", "confirmed_by": "Alice Example", "now": NOW,
    })
    assert isinstance(blank_token, ToolError) and blank_token.details["reason"] == "invalid_input"
    plan = loaded.call_tool("office_escalate_plan", {"kind": "duress", "now": NOW})
    no_name = loaded.call_tool("office_confirm_authority_call", {
        "token": plan["confirm_token"], "confirmed_by": "   ", "now": NOW,
    })
    assert isinstance(no_name, ToolError) and no_name.details["reason"] == "invalid_input"


def test_confirm_logs_human_dial_without_a_voice_gateway(loaded, fake_http):
    plan = loaded.call_tool("office_escalate_plan", {"kind": "intrusion", "now": NOW})
    result = loaded.call_tool("office_confirm_authority_call", {
        "token": plan["confirm_token"].lower(), "confirmed_by": "Alice Example",
        "note": "Calling from reception", "now": "2027-01-04T09:00:30Z",
    })
    assert result["confirmed"] is True and result["logged"] is True
    assert result["token"] == plan["confirm_token"] and result["number"] == "911" and result["service"] == "police"
    assert result["confirmed_by"] == "Alice Example" and result["at"] == "2027-01-04T09:00:30Z"
    assert result["dialed_by_human"] is True and result["plugin_dialed"] is False
    assert result["voice_gateway"]["configured"] is False and result["voice_gateway"]["requested"] is False
    assert "human must place the call" in result["note"]
    assert fake_http.requests == []
    events = loaded.call_tool("office_events", {"kind": "authority_call_confirmed"})
    assert events["count"] == 1
    detail = events["events"][0]["detail"]
    assert detail["dialed_by_human"] is True and detail["confirmed_by"] == "Alice Example"
    assert detail["number"] == "911" and detail["note"] == "Calling from reception"
    assert loaded.call_tool("office_events", {"kind": "authority_call_requested"})["count"] == 0


def test_confirm_token_is_single_use_and_expires(loaded):
    plan = loaded.call_tool("office_escalate_plan", {"kind": "duress", "now": NOW})
    token = plan["confirm_token"]
    first = loaded.call_tool("office_confirm_authority_call", {
        "token": token, "confirmed_by": "Alice Example", "now": "2027-01-04T09:00:30Z",
    })
    assert first["confirmed"] is True
    reuse = loaded.call_tool("office_confirm_authority_call", {
        "token": token, "confirmed_by": "Alice Example", "now": "2027-01-04T09:00:40Z",
    })
    assert isinstance(reuse, ToolError) and reuse.details["reason"] == "token_used"
    expired_plan = loaded.call_tool("office_escalate_plan", {"kind": "duress", "now": "2027-01-04T09:01:00Z"})
    expired = loaded.call_tool("office_confirm_authority_call", {
        "token": expired_plan["confirm_token"], "confirmed_by": "Alice Example", "now": "2027-01-04T09:11:01Z",
    })
    assert isinstance(expired, ToolError) and expired.details["reason"] == "token_expired"


def test_confirm_with_voice_gateway_posts_one_request_with_bearer(make_host, fake_http, tmp_path):
    fake_http.respond("voice.example.test", 200, {"ok": True, "message": "queued"})
    host = make_host(
        settings={"voice_gateway_webhook_url": "https://voice.example.test/call"},
        secrets={"EVA_OFFICE_VOICE_TOKEN": "voice-secret"},
    )
    import_site(host, tmp_path)
    plan = host.call_tool("office_escalate_plan", {"kind": "fire", "location": "Kitchen", "now": NOW})
    assert fake_http.requests == []  # building a plan never sends anything
    result = host.call_tool("office_confirm_authority_call", {
        "token": plan["confirm_token"], "confirmed_by": "Alice Example", "now": "2027-01-04T09:00:30Z",
    })
    gateway = result["voice_gateway"]
    assert gateway["configured"] is True and gateway["requested"] is True
    assert gateway["ok"] is True and gateway["status"] == 200 and gateway["detail"] == "queued"
    assert result["plugin_dialed"] is False and result["dialed_by_human"] is True
    assert len(fake_http.requests) == 1
    request = fake_http.requests[0]
    assert request["method"] == "POST" and request["url"] == "https://voice.example.test/call"
    assert request["headers"]["Authorization"] == "Bearer voice-secret"
    payload = request["json"]
    assert payload["number"] == "911" and payload["service"] == "fire"
    assert payload["confirmed_by"] == "Alice Example" and payload["confirmed_at"] == "2027-01-04T09:00:30Z"
    assert payload["site"] == "Harbour House" and payload["event"] == "authority_call_requested"
    assert "Harbour House, 12 Quay Street, Testville" in payload["script"]
    events = host.call_tool("office_events", {"kind": "authority_call_requested"})
    assert events["count"] == 1 and events["events"][0]["detail"]["ok"] is True
    assert host.call_tool("office_events", {"kind": "authority_call_confirmed"})["count"] == 1


def test_voice_gateway_failure_still_logs_the_confirmed_dial(make_host, fake_http, tmp_path):
    fake_http.respond("voice.example.test", 500, {"ok": False, "message": "gateway down"})
    host = make_host(settings={"voice_gateway_webhook_url": "https://voice.example.test/call"})
    import_site(host, tmp_path)
    plan = host.call_tool("office_escalate_plan", {"kind": "duress", "now": NOW})
    result = host.call_tool("office_confirm_authority_call", {
        "token": plan["confirm_token"], "confirmed_by": "Alice Example", "now": "2027-01-04T09:00:30Z",
    })
    assert result["confirmed"] is True and result["logged"] is True
    assert result["voice_gateway"]["ok"] is False and result["voice_gateway"]["status"] == 500
    assert result["voice_gateway"]["detail"] == "gateway down"
    assert host.call_tool("office_events", {"kind": "authority_call_confirmed"})["count"] == 1
    requested = host.call_tool("office_events", {"kind": "authority_call_requested"})
    assert requested["count"] == 1 and requested["events"][0]["detail"]["ok"] is False


def test_panic_raises_alarm_optional_lockdown_and_returns_plan(loaded, fake_http):
    out = loaded.call_tool("office_panic", {
        "kind": "duress", "location": "Reception", "note": "Person at the desk", "lockdown": True, "now": MON_0900,
    })
    assert out["panic"]["kind"] == "duress" and out["panic"]["location"] == "Reception"
    assert out["panic"]["severity"] == "critical" and isinstance(out["panic"]["alarm_id"], int)
    assert "Reception" in out["panic"]["message"]
    assert out["lockdown"]["mode"] == "lockdown" and out["lockdown"]["changed"] is True
    plan = out["plan"]
    assert plan["kind"] == "duress" and plan["panic"] is True and plan["service"] == "police"
    assert plan["number"] == "911" and plan["location"] == "Reception"
    assert "duress at Reception" in plan["script"] and "Person at the desk" in plan["script"]
    assert TOKEN_RE.match(plan["confirm_token"])
    overview = loaded.call_tool("office_site", {})
    assert len(overview["active_alarms"]) == 1
    assert overview["active_alarms"][0]["rule_id"] == "panic" and overview["active_alarms"][0]["severity"] == "critical"
    assert overview["mode"]["name"] == "lockdown"
    assert loaded.call_tool("office_events", {"kind": "panic"})["count"] == 1
    assert loaded.call_tool("office_events", {"kind": "mode_changed"})["count"] == 1
    assert fake_http.requests == []
    confirmed = loaded.call_tool("office_confirm_authority_call", {
        "token": plan["confirm_token"], "confirmed_by": "Alice Example", "now": "2027-01-04T14:00:30Z",
    })
    assert confirmed["confirmed"] is True and confirmed["dialed_by_human"] is True


def test_panic_medical_without_lockdown_leaves_mode(loaded):
    out = loaded.call_tool("office_panic", {
        "kind": "medical", "location": "Kitchen", "note": "Collapsed", "now": MON_0900,
    })
    assert out["lockdown"] is None
    assert out["plan"]["service"] == "medical" and out["plan"]["number"] == "911"
    assert loaded.call_tool("office_mode", {"action": "get"})["mode"] == "normal"
    assert len(loaded.call_tool("office_site", {})["active_alarms"]) == 1


def test_panic_rejects_unknown_kind_directly(host, tmp_path, plugin_module):
    from conftest import submodule

    import_site(host, tmp_path)
    service = submodule("service")
    util = submodule("util")
    db = submodule("db")
    with pytest.raises(util.OfficeError) as caught:
        with db.session(host.services.data_dir) as conn:
            service.panic(host.services, conn, kind="alien", now=util.parse_now(NOW))
    assert caught.value.reason == "invalid_input"