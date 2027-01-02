"""Reticulum app: simulator transport, identities and message store (offline)."""
from __future__ import annotations

import pytest
from hermes_sdk import ToolError
from hermes_sdk.testing import FakeServices

from reticulum_test_support import ROOT, load_package, submodule

PEER = "a1b2c3d4e5f60718293a4b5c6d7e8f90"


def _services(tmp_path, **settings):
    return FakeServices(profile_home=tmp_path, settings=settings).to_services()


def test_manifest_and_tool_declarations():
    module = load_package()
    names = sorted(tool.name for tool in module.plugin.tools)
    assert names == sorted(["rns_send", "rns_messages", "rns_identities", "rns_announce", "rns_status"])
    text = (ROOT / "plugin.yaml").read_text(encoding="utf-8")
    for name in names:
        assert f"  - {name}" in text
    assert "name: reticulum" in text and "manifest_version: 2" in text


def test_announce_identities_and_send_by_name(tmp_path):
    tools = submodule("tools")
    services = _services(tmp_path)
    announced = tools.announce(services)
    assert announced["ok"] and announced["local"] is True and len(announced["hash"]) == 32
    identities = tools.identities(services, tools.IdentitiesParams(
        action="add", identity=PEER, name="Field Radio", trusted=True))
    assert any(i["hash"] == PEER and i["display_name"] == "Field Radio" and i["trusted"]
               for i in identities["identities"])
    sent = tools.send(services, tools.SendParams(destination="Field Radio", body="Hello over LXMF",
                                                 title="Greeting", kind="text"))
    assert sent["ok"] and sent["message"]["status"] == "sent"
    assert sent["message"]["destination"] == PEER
    assert sent["message"]["title"] == "Greeting"
    status = tools.status(services)
    assert status["transport"] == "sim" and status["messages"]["out"] == 1


def test_incoming_messages_dedupe_and_identity_learning(tmp_path):
    tools = submodule("tools")
    services = _services(tmp_path)
    store = submodule("store")
    service = store.RnsService(services)
    incoming = service.ingest_incoming({"uid": "m1", "from": PEER, "title": "Report", "body": "All quiet"})
    assert incoming["ok"] and not incoming["deduplicated"]
    duplicate = service.ingest_incoming({"uid": "m1", "from": PEER, "title": "Report", "body": "All quiet"})
    assert duplicate["deduplicated"] is True
    messages = tools.messages(services, tools.MessagesParams(direction="in"))
    assert messages["count"] == 1 and messages["messages"][0]["body"] == "All quiet"
    identities = tools.identities(services, tools.IdentitiesParams(action="list"))
    assert any(i["hash"] == PEER for i in identities["identities"])
    removed = tools.identities(services, tools.IdentitiesParams(action="remove", identity=PEER))
    assert all(i["hash"] != PEER for i in removed["identities"])
    assert isinstance(tools.send(services, tools.SendParams(destination="Unknown Node", body="x")), ToolError)
    assert isinstance(tools.send(services, tools.SendParams(destination=PEER, body="   ")), ToolError)


def test_rns_transport_reports_missing_library_without_network(tmp_path):
    tools = submodule("tools")
    services = _services(tmp_path, transport="rns")
    status = tools.status(services)
    assert status["transport"] == "rns"
    result = tools.send(services, tools.SendParams(destination=PEER, body="No RNS stack installed"))
    assert result["ok"] is False and result["message"]["status"] == "failed"
    assert result.get("error")
    store = submodule("store")
    with pytest.raises(store.RnsError):
        store.RnsService(services).inject_sim(**{"from": PEER, "body": "x"})
