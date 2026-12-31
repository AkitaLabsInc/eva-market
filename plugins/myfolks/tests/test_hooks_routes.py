"""SDK hooks (guard, wake word, turn note), JSON API routes and desktop_service."""

from __future__ import annotations

import json

import pytest

from hermes_sdk.hooks import Inbound, ToolProposed, TurnInput
from hermes_sdk.platform import HttpRoute, RouteRequest

from conftest import messaging_session, make_services, run_slash


# ── hooks ─────────────────────────────────────────────────────────────────────


def test_guard_blocks_agent_tools_naming_the_store(make_host, mod):
    host = make_host()
    with host:
        store_path = host.services.data_dir / "store.enc"
        blocked = host.fire_hook(
            "pre_tool_call", ToolProposed(tool_name="read_file", args={"path": str(store_path)})
        )
        assert blocked == [{"action": "block", "message": mod("messages").AI_BLOCKED}]
        allowed = host.fire_hook(
            "pre_tool_call", ToolProposed(tool_name="read_file", args={"path": "/tmp/notes.txt"})
        )
        assert allowed == [None]
        terminal = host.fire_hook(
            "pre_tool_call", ToolProposed(tool_name="terminal", args={"command": "eva myfolks export /tmp/x"})
        )
        assert terminal[0]["action"] == "block"
        history = host.fire_hook(
            "pre_tool_call", ToolProposed(tool_name="terminal", args={"command": "tail -5 .hermes_history"})
        )
        assert history[0]["action"] == "block"


def test_guard_failure_blocks_names_and_notes_owner(vault, mod, monkeypatch):
    guard = mod("guard")
    monkeypatch.setattr(guard, "protected_paths", lambda *a, **k: 1 / 0)
    assert guard.pre_tool_call("read_file", {"path": "/x"}, services=None, data_dir=vault.directory, profile_home=vault.directory.parent) is None
    assert guard.pre_tool_call("terminal", {"command": "cat plugin-data/myfolks/store.enc"}, services=None, data_dir=vault.directory, profile_home=vault.directory.parent) == mod("messages").AI_BLOCKED
    assert guard.take_failure_notice(vault.directory) is True
    assert guard.take_failure_notice(vault.directory) is False


def test_wake_word_rewrites_only_at_the_start(make_host):
    host = make_host()
    with host:
        rewritten = host.fire_hook(
            "pre_gateway_dispatch",
            Inbound(ingress_variant="messaging", source_view={"platform": "telegram"}, text="Myfolks, mel dog"),
        )
        assert rewritten == [{"action": "rewrite", "text": "/contacts mel dog"}]
        assert host.fire_hook(
            "pre_gateway_dispatch",
            Inbound(ingress_variant="messaging", source_view={"platform": "telegram"}, text="I installed myfolks yesterday"),
        ) == [None]


def test_wake_word_uses_configured_setting(make_host):
    host = make_host(settings={"wake_word": "folks"})
    with host:
        rewritten = host.fire_hook(
            "pre_gateway_dispatch",
            Inbound(ingress_variant="messaging", source_view={}, text="Folks: mel dog"),
        )
        assert rewritten == [{"action": "rewrite", "text": "/contacts mel dog"}]
    host2 = make_host(settings={"wake_word": ""})
    with host2:
        assert host2.fire_hook(
            "pre_gateway_dispatch",
            Inbound(ingress_variant="messaging", source_view={}, text="myfolks mel"),
        ) == [None]


def _input(text, platform="telegram"):
    return TurnInput(user_message=text, conversation_history=[], is_first_turn=True, platform=platform)


def test_turn_note_added_only_when_ai_tool_off_and_wake_word_mentioned(make_host, mod):
    host = make_host()
    with host:
        note = host.fire_hook("pre_llm_call", _input("I installed myfolks yesterday"))
        assert '"myfolks" or /myfolks' in note[0]["context"]
        assert "Ollie" not in note[0]["context"]
        local = host.fire_hook("pre_llm_call", _input("MyFolks: what is mel's dog called", platform="cli"))
        assert local[0]["context"].count("/myfolks") == 1
        assert host.fire_hook("pre_llm_call", _input("hi")) == [None]
    on_host = make_host(settings={"ai_tool": True})
    with on_host:
        assert on_host.fire_hook("pre_llm_call", _input("I installed myfolks yesterday")) == [None]
    off_host = make_host(settings={"wake_word": ""})
    with off_host:
        assert off_host.fire_hook("pre_llm_call", _input("I installed myfolks yesterday")) == [None]


def test_turn_blocks_myfolks_command_that_reached_the_ai(make_host):
    host = make_host()
    with host:
        blocked = host.fire_hook("pre_llm_call", _input("/myfolks priya"))
        assert blocked[0]["action"] == "block"
        assert blocked[0]["message"] == "Use myfolks <question> while Eva is busy."
        assert host.fire_hook("pre_llm_call", _input("/myfolks priya", platform="cli"))[0].get("action") != "block"


# ── HTTP routes ───────────────────────────────────────────────────────────────


def _call_route(plugin_module, services, method, template, *, params=None, body=None):
    route = next(
        r
        for r in plugin_module.plugin.endpoints
        if isinstance(r, HttpRoute) and r.method == method and r.path == template
    )
    path = template
    for key, value in (params or {}).items():
        path = path.replace("{" + key + "}", str(value))
    encoded = b"" if body is None else json.dumps(body).encode("utf-8")
    request = RouteRequest(method, path, params or {}, {}, encoded, "application/json")
    response = route.callback(services, request)
    payload = json.loads(response.body) if response.body else None
    return response.status, payload


def test_http_routes_status_setup_people_lines_find_undo(make_host, plugin_module):
    host = make_host()
    with host:
        services = host.services.to_services()
        assert _call_route(plugin_module, services, "GET", "/status") == (200, {"state": "not_set_up"})
        status, setup = _call_route(plugin_module, services, "POST", "/setup")
        assert status == 200 and setup["state"] == "ready"
        assert len(setup["code"].split("-")) == 8
        assert _call_route(plugin_module, services, "GET", "/status")[1] == {
            "state": "ready",
            "cards": 0,
            "review": 0,
            "wake_word": "myfolks",
        }
        status, created = _call_route(
            plugin_module, services, "POST", "/people", body={"name": "Priya", "first_detail": "likes tea"}
        )
        assert status == 200 and created["state"] == "ready"
        card_id = created["card"]["id"]
        assert _call_route(
            plugin_module, services, "POST", "/cards/{card_id}/lines", params={"card_id": card_id}, body={"text": "is allergic to peanuts"}
        )[1]["message"] == "Saved to Priya. Undo: /myfolks undo"
        status, detail = _call_route(plugin_module, services, "GET", "/cards/{card_id}", params={"card_id": card_id})
        assert status == 200 and [line["text"] for line in detail["lines"]] == ["likes tea", "is allergic to peanuts"]
        assert detail["lines"][1]["receipt"].endswith(" from Eva API")
        status, answer = _call_route(plugin_module, services, "POST", "/find", body={"query": "priya allergy"})
        assert status == 200 and answer["answer"]["kind"] == "direct"
        assert answer["answer"]["lines"][0]["text"] == "is allergic to peanuts"
        # edit, hide, undo, rename, delete
        line_id = detail["lines"][1]["id"]
        edited = _call_route(
            plugin_module, services, "POST", "/lines/{line_id}/edit", params={"line_id": line_id}, body={"text": "is allergic to shellfish"}
        )[1]
        assert edited["state"] == "ready"
        # undo the edit while it is still the latest change
        assert _call_route(plugin_module, services, "POST", "/undo", body={"change_id": edited["change_id"]})[1]["state"] == "ready"
        restored = _call_route(plugin_module, services, "GET", "/cards/{card_id}", params={"card_id": card_id})[1]
        active_line_id = [line for line in restored["lines"] if line["text"] == "is allergic to peanuts"][0]["id"]
        assert _call_route(
            plugin_module, services, "POST", "/lines/{line_id}/hidden", params={"line_id": active_line_id}, body={"hidden": True}
        )[1] == {"state": "ready"}
        hidden_detail = _call_route(plugin_module, services, "GET", "/cards/{card_id}", params={"card_id": card_id})[1]
        assert [line for line in hidden_detail["lines"] if line["text"] == "is allergic to peanuts"][0]["private"] is True
        renamed = _call_route(
            plugin_module, services, "POST", "/cards/{card_id}/rename", params={"card_id": card_id}, body={"name": "Priya Sharma"}
        )[1]
        assert renamed["state"] == "ready"
        assert _call_route(plugin_module, services, "POST", "/cards/{card_id}/delete", params={"card_id": card_id})[1]["state"] == "ready"
        assert _call_route(plugin_module, services, "GET", "/status")[1]["cards"] == 0
        assert _call_route(plugin_module, services, "GET", "/review")[1] == {"state": "ready", "items": []}


def test_http_routes_validation_and_review(make_host, plugin_module, mod):
    host = make_host()
    with host:
        services = host.services.to_services()
        assert _call_route(plugin_module, services, "POST", "/find", body={})[0] == 200
        assert _call_route(plugin_module, services, "POST", "/find", body={"query": 4})[0] == 422
        assert _call_route(plugin_module, services, "GET", "/cards/{card_id}", params={"card_id": "x"})[0] == 422
        assert _call_route(plugin_module, services, "POST", "/undo", body={"change_id": "1"})[0] == 422
        assert _call_route(plugin_module, services, "POST", "/setup")[1]["state"] == "ready"
        vault = mod("vault").Vault(services.data_dir, keys=mod("device_key").DeviceKeys(services.data_dir, use_keychain=False))
        mod("commands").handle('save "Noor Hasan" likes tea', platform="cli", vault=vault)
        with vault.write() as connection:
            mod("importer").apply_contacts(
                connection,
                [mod("importer").Incoming(name="Noor Hassan", details=["likes jazz"])],
                "test import",
            )
        items = _call_route(plugin_module, services, "GET", "/review")[1]["items"]
        assert len(items) == 1 and items[0]["candidates"][0]["name"] == "Noor Hasan"
        status, resolved = _call_route(
            plugin_module, services, "POST", "/review/{item_id}",
            params={"item_id": items[0]["id"]}, body={"action": "merge", "card_id": items[0]["candidates"][0]["id"]},
        )
        assert status == 200 and resolved["state"] == "ready"
        assert _call_route(plugin_module, services, "GET", "/review")[1]["items"] == []


def test_desktop_service_direct(vault, mod):
    service = mod("desktop_service")
    handle = mod("commands").handle
    handle("save Priya is allergic to peanuts", platform="cli", vault=vault)
    handle("save Biscuit birthday March 3", platform="cli", vault=vault)
    handle("link Priya dog Biscuit", platform="cli", vault=vault)
    assert service.status(vault)["cards"] == 2
    assert [card["name"] for card in service.find("", vault)["cards"]] == ["Biscuit", "Priya"]
    answer = service.find("priya alergic", vault)["answer"]
    assert answer["kind"] == "direct" and answer["lines"][0]["text"] == "is allergic to peanuts"
    assert service.find("priya dog birthday", vault)["answer"]["card"]["name"] == "Biscuit"
    assert service.card_detail(99, vault) == {"state": "missing"}
    assert "wake word" not in json.dumps(service.status(vault, wake_word="myfolks"))
