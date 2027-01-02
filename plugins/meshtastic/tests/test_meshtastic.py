"""Meshtastic app: simulator transport, nodes, channels and swarm envelopes (offline)."""
from __future__ import annotations

import json

import pytest
from hermes_sdk.testing import FakeServices

from meshtastic_test_support import ROOT, load_package, submodule


def _services(tmp_path, **settings):
    return FakeServices(profile_home=tmp_path, settings=settings).to_services()


def test_manifest_and_tool_declarations():
    module = load_package()
    names = sorted(tool.name for tool in module.plugin.tools)
    assert names == sorted(["mesh_send", "mesh_messages", "mesh_nodes", "mesh_channels",
                            "mesh_swarm", "mesh_status"])
    text = (ROOT / "plugin.yaml").read_text(encoding="utf-8")
    for name in names:
        assert f"  - {name}" in text
    assert "name: meshtastic" in text and "manifest_version: 2" in text


def test_send_receive_nodes_and_channels_in_simulator(tmp_path):
    tools = submodule("tools")
    services = _services(tmp_path)
    channels = tools.channels(services)
    assert channels["channels"][0] == {"name": "primary", "index": 0, "default": True}
    out = tools.send(services, tools.SendParams(to="^all", text="Hello mesh", want_ack=True))
    assert out["ok"] and out["message"]["status"] == "delivered"
    assert out["message"]["direction"] == "out" and out["message"]["channel"] == "primary"
    store = submodule("store")
    incoming = store.MeshService(services).inject_sim(**{
        "from": "!a1b2c3d4", "to": "^all", "text": "Ping from field", "long_name": "Field One",
        "short_name": "F1", "lat": 43.2, "lon": -79.2, "snr": 7.5})
    assert incoming["ok"] and not incoming["deduplicated"]
    nodes = tools.nodes(services)["nodes"]
    assert nodes[0]["node_id"] == "!a1b2c3d4" and nodes[0]["long_name"] == "Field One"
    assert nodes[0]["lat"] == 43.2 and nodes[0]["snr"] == 7.5
    reply = tools.send(services, tools.SendParams(to="Field One", text="Reply here"))
    assert reply["message"]["recipient"] == "!a1b2c3d4"
    duplicate = store.MeshService(services).ingest_incoming(
        {"uid": incoming["message"]["uid"], "from": "!a1b2c3d4", "body": "Ping from field"})
    assert duplicate["deduplicated"] is True
    inbound = tools.messages(services, tools.MessagesParams(direction="in"))
    assert inbound["count"] == 1
    status = tools.status(services)
    assert status["transport"] == "sim" and status["nodes"] == 1 and status["messages"]["out"] == 2


def test_swarm_send_inbox_ack_and_status(tmp_path):
    tools = submodule("tools")
    services = _services(tmp_path)
    sent = tools.swarm(services, tools.SwarmParams(action="send", type="task", to="^all",
                                                   payload={"job": "watch north gate"}, ttl=2))
    assert sent["ok"] is True
    message = sent["message"]
    assert message["kind"] == "swarm"
    envelope = json.loads(message["body"])
    assert envelope["type"] == "task" and envelope["ttl"] == 2
    assert envelope["data"] == {"job": "watch north gate"}
    store = submodule("store")
    inbound_envelope = {"id": "abc123", "type": "status", "from": "!a1b2c3d4", "to": "eva-node",
                        "ttl": 3, "t": 1798839000, "data": {"battery": 88}}
    store.MeshService(services).ingest_incoming({
        "from": "!a1b2c3d4", "to": "eva-node", "body": json.dumps(inbound_envelope)})
    inbox = tools.swarm(services, tools.SwarmParams(action="inbox"))
    assert inbox["count"] == 1
    assert inbox["messages"][0]["type"] == "status"
    assert inbox["messages"][0]["payload"] == {"battery": 88}
    acked = tools.swarm(services, tools.SwarmParams(action="ack", to="!a1b2c3d4", about="abc123",
                                                    status="done"))
    assert acked["ok"] is True
    ack_env = json.loads(acked["message"]["body"])
    assert ack_env["type"] == "ack" and ack_env["data"] == {"about": "abc123", "status": "done"}
    summary = tools.swarm(services, tools.SwarmParams(action="status"))
    assert summary["ok"] and any(row["type"] == "task" for row in summary["counts"])


def test_failed_transport_is_recorded_and_bad_args_rejected(tmp_path):
    tools = submodule("tools")
    services = _services(tmp_path, transport="serial", serial_port="")
    result = tools.send(services, tools.SendParams(to="^all", text="No radio attached"))
    assert result["ok"] is False
    assert result["message"]["status"] == "failed"
    assert result.get("error")
    store = submodule("store")
    with pytest.raises(store.MeshError):
        store.MeshService(services).send(to="^all", text="x", priority="urgent")
    with pytest.raises(store.MeshError):
        store.MeshService(services).send(to="", text="x")
    with pytest.raises(store.MeshError):
        store.MeshService(services).swarm(action="send", type="explode", to="^all", payload={})
