"""Meshtastic app: simulator transport, nodes, channels and swarm envelopes (offline)."""
from __future__ import annotations

import json

import pytest
from hermes_sdk import ToolError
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


def _reason(result):
    assert isinstance(result, ToolError), result
    return result.details.get("reason")


def test_node_updates_advance_last_heard_and_preserve_fields(tmp_path):
    tools = submodule("tools")
    store = submodule("store")
    services = _services(tmp_path)
    svc = store.MeshService(services)
    svc.ingest_incoming({"uid": "n1", "from": "!node1", "body": "one", "at": 1000,
                         "long_name": "Node One", "snr": 1.0})
    svc.ingest_incoming({"uid": "n2", "from": "!node1", "body": "two", "at": 2000})
    nodes = tools.nodes(services)["nodes"]
    assert len(nodes) == 1  # deduped by node id, not duplicated per packet
    node = nodes[0]
    assert node["last_heard"] == 2000  # a later packet must advance last_heard
    assert node["long_name"] == "Node One" and node["snr"] == 1.0  # omitted fields preserved
    svc.ingest_incoming({"uid": "n3", "from": "!node1", "body": "three", "at": 3000, "snr": 9.5})
    node = tools.nodes(services)["nodes"][0]
    assert node["last_heard"] == 3000 and node["snr"] == 9.5
    # an out-of-order older packet must not move last_heard backwards
    svc.ingest_incoming({"uid": "n4", "from": "!node1", "body": "late", "at": 1500})
    assert tools.nodes(services)["nodes"][0]["last_heard"] == 3000
    # a second, newer node sorts first by last_heard
    svc.ingest_incoming({"uid": "n5", "from": "!node2", "body": "newer", "at": 4000})
    assert [n["node_id"] for n in tools.nodes(services)["nodes"]] == ["!node2", "!node1"]


def test_send_validation_reasons(tmp_path):
    tools = submodule("tools")
    store = submodule("store")
    services = _services(tmp_path)
    assert _reason(tools.send(services, tools.SendParams(to="", text="x"))) == "bad_target"
    assert _reason(tools.send(services, tools.SendParams(to="^all", text=""))) == "bad_message"
    assert _reason(tools.send(services, tools.SendParams(to="^all", text="x" * 1201))) == "bad_message"
    assert _reason(tools.send(services, tools.SendParams(to="^all", text="x", channel="Bad Channel!"))) == "bad_channel"
    # exactly 1200 chars passes; channel names are lowercased before validation
    ok = tools.send(services, tools.SendParams(to="^all", text="x" * 1200, channel="PRIMARY"))
    assert ok["ok"] and ok["message"]["channel"] == "primary"
    svc = store.MeshService(services)
    with pytest.raises(store.MeshError) as excinfo:
        svc.send(to="^all", text="x", priority="urgent")
    assert excinfo.value.reason == "bad_priority"
    with pytest.raises(store.MeshError) as excinfo:
        svc.send(to="^all", text="x", kind="memo")
    assert excinfo.value.reason == "bad_kind"
    # schema layer rejects bad priority/kind before the handler runs
    with pytest.raises(Exception):
        tools.SendParams(to="^all", text="x", priority="urgent")


def test_send_target_resolution(tmp_path):
    tools = submodule("tools")
    store = submodule("store")
    services = _services(tmp_path)
    store.MeshService(services).ingest_incoming(
        {"from": "!a1b2c3d4", "text": "hi", "long_name": "Field One", "short_name": "F1"})
    by_id = tools.send(services, tools.SendParams(to="!a1b2c3d4", text="a"))
    by_long = tools.send(services, tools.SendParams(to="field one", text="b"))
    by_short = tools.send(services, tools.SendParams(to="f1", text="c"))
    assert by_id["message"]["recipient"] == "!a1b2c3d4"
    assert by_long["message"]["recipient"] == "!a1b2c3d4"
    assert by_short["message"]["recipient"] == "!a1b2c3d4"
    broadcast = tools.send(services, tools.SendParams(to="^all", text="d"))
    assert broadcast["message"]["recipient"] == "^all"
    # unknown names fall through as a literal destination (documented store behaviour)
    unknown = tools.send(services, tools.SendParams(to="!deadbeef", text="e"))
    assert unknown["ok"] and unknown["message"]["recipient"] == "!deadbeef"


def test_sent_vs_delivered_status_and_ack(tmp_path):
    tools = submodule("tools")
    services = _services(tmp_path)
    sent = tools.send(services, tools.SendParams(to="^all", text="plain"))
    assert sent["message"]["status"] == "sent" and sent["message"]["delivered_at"] is None
    acked = tools.send(services, tools.SendParams(to="^all", text="ack me", want_ack=True))
    assert acked["message"]["status"] == "delivered" and acked["message"]["delivered_at"] is not None
    assert acked["message"]["want_ack"] == 1


def test_inbound_storage_query_filters(tmp_path):
    tools = submodule("tools")
    store = submodule("store")
    services = _services(tmp_path)
    svc = store.MeshService(services)
    svc.ingest_incoming({"uid": "q1", "from": "!n1", "body": "alert one", "kind": "alert",
                         "channel": "ops", "at": 1000})
    svc.ingest_incoming({"uid": "q2", "from": "!n2", "body": "plain", "kind": "text",
                         "channel": "primary", "at": 2000})
    tools.send(services, tools.SendParams(to="^all", text="outbound", kind="status", channel="ops"))
    assert tools.messages(services, tools.MessagesParams(direction="in"))["count"] == 2
    assert tools.messages(services, tools.MessagesParams(direction="out"))["count"] == 1
    assert tools.messages(services, tools.MessagesParams(kind="alert"))["count"] == 1
    assert tools.messages(services, tools.MessagesParams(status="received"))["count"] == 2
    assert tools.messages(services, tools.MessagesParams(channel="ops"))["count"] == 2
    combined = tools.messages(services, tools.MessagesParams(direction="in", kind="alert", channel="ops"))
    assert combined["count"] == 1 and combined["messages"][0]["body"] == "alert one"
    since = tools.messages(services, tools.MessagesParams(since=str(1500)))
    assert all(m["at"] >= 1500 for m in since["messages"]) and since["count"] == 2
    first_id = svc.messages(direction="in")[0]["id"]
    polled = tools.messages(services, tools.MessagesParams(since_id=first_id))
    assert [m["id"] for m in polled["messages"]] == sorted(m["id"] for m in polled["messages"])
    assert first_id not in [m["id"] for m in polled["messages"]]
    limited = tools.messages(services, tools.MessagesParams(limit=1))
    assert limited["count"] == 1
    with pytest.raises(store.MeshError) as excinfo:
        svc.messages(direction="sideways")
    assert excinfo.value.reason == "bad_query"
    with pytest.raises(store.MeshError) as excinfo:
        svc.messages(since="not-a-time")
    assert excinfo.value.reason == "bad_query"
    with pytest.raises(store.MeshError) as excinfo:
        svc.message_get(99999)
    assert excinfo.value.reason == "not_found"


def test_ingest_coerces_unknown_kind_and_leaves_plain_bodies_alone(tmp_path):
    tools = submodule("tools")
    store = submodule("store")
    services = _services(tmp_path)
    svc = store.MeshService(services)
    svc.ingest_incoming({"uid": "k1", "from": "!n1", "body": "{not json", "kind": "bogus"})
    svc.ingest_incoming({"uid": "k2", "from": "!n1", "body": "plain text"})
    rows = tools.messages(services, tools.MessagesParams(direction="in"))["messages"]
    assert {m["kind"] for m in rows} == {"text"}
    assert tools.swarm(services, tools.SwarmParams(action="inbox"))["count"] == 0


def test_swarm_outbox_inbox_filters_and_status(tmp_path):
    tools = submodule("tools")
    store = submodule("store")
    services = _services(tmp_path)
    tools.swarm(services, tools.SwarmParams(action="send", type="task", to="^all", payload={"job": 1}))
    tools.swarm(services, tools.SwarmParams(action="send", type="msg", to="!n1", payload={"hello": 2}))
    outbox = tools.swarm(services, tools.SwarmParams(action="outbox"))
    assert outbox["count"] == 2
    assert tools.swarm(services, tools.SwarmParams(action="outbox", type="task"))["count"] == 1
    assert tools.swarm(services, tools.SwarmParams(action="outbox", status="sent"))["count"] == 2
    assert tools.swarm(services, tools.SwarmParams(action="outbox", status="received"))["count"] == 0
    envelope = {"id": "in1", "type": "alert", "from": "!n9", "to": "eva-node", "ttl": 3, "data": {"x": 1}}
    store.MeshService(services).ingest_incoming({"from": "!n9", "body": json.dumps(envelope)})
    inbox = tools.swarm(services, tools.SwarmParams(action="inbox", type="alert"))
    assert inbox["count"] == 1 and inbox["messages"][0]["status"] == "received"
    assert tools.swarm(services, tools.SwarmParams(action="inbox", type="task"))["count"] == 0
    summary = tools.swarm(services, tools.SwarmParams(action="status"))
    by_key = {(r["direction"], r["type"]): r["count"] for r in summary["counts"]}
    assert by_key[("out", "task")] == 1 and by_key[("in", "alert")] == 1


def test_swarm_validation_reasons(tmp_path):
    tools = submodule("tools")
    store = submodule("store")
    services = _services(tmp_path)
    assert _reason(tools.swarm(services, tools.SwarmParams(action="ack", to="!n1"))) == "bad_target"
    assert _reason(tools.swarm(services, tools.SwarmParams(action="send", type="task"))) == "bad_target"
    assert _reason(tools.swarm(services, tools.SwarmParams(action="send", type="explode", to="^all"))) == "bad_payload"
    svc = store.MeshService(services)
    with pytest.raises(store.MeshError) as excinfo:
        svc.swarm(action="bogus")
    assert excinfo.value.reason == "bad_action"
    with pytest.raises(store.MeshError) as excinfo:
        svc.send(to="^all", kind="swarm", payload="not-an-object")
    assert excinfo.value.reason == "bad_payload"
    with pytest.raises(store.MeshError) as excinfo:
        svc.send(to="^all", kind="swarm", payload={"data": {}})
    assert excinfo.value.reason == "bad_payload"


def test_swarm_ttl_is_clamped_to_hop_range(tmp_path):
    tools = submodule("tools")
    services = _services(tmp_path)
    high = tools.swarm(services, tools.SwarmParams(action="send", type="msg", to="^all", payload={}, ttl=99))
    assert json.loads(high["message"]["body"])["ttl"] == 15
    low = tools.swarm(services, tools.SwarmParams(action="send", type="msg", to="^all", payload={}, ttl=-4))
    assert json.loads(low["message"]["body"])["ttl"] == 0
    exact = tools.swarm(services, tools.SwarmParams(action="send", type="msg", to="^all", payload={}, ttl=7))
    assert json.loads(exact["message"]["body"])["ttl"] == 7
    outbox = tools.swarm(services, tools.SwarmParams(action="outbox", type="msg"))["messages"]
    assert {m["ttl"] for m in outbox} == {15, 0, 7}


def test_channels_deduped_and_default_marked(tmp_path):
    tools = submodule("tools")
    services = _services(tmp_path, channels="primary,ops,primary, OPS ,remote", default_channel="ops")
    channels = tools.channels(services)["channels"]
    assert [c["name"] for c in channels] == ["primary", "ops", "remote"]
    assert [c["index"] for c in channels] == [0, 1, 2]
    assert [c["default"] for c in channels] == [False, True, False]


def test_missing_radio_degrades_to_failed_record(tmp_path):
    tools = submodule("tools")
    services = _services(tmp_path, transport="serial", serial_port="")
    status = tools.status(services)
    assert status["transport"] == "serial" and status["transport_available"] is False
    result = tools.send(services, tools.SendParams(to="^all", text="no radio"))
    assert result["ok"] is False and result["message"]["status"] == "failed" and result.get("error")
    status = tools.status(services)
    assert status["failed"] == 1 and status["messages"]["out"] == 1
    # sim injection is refused on a non-sim transport
    store = submodule("store")
    with pytest.raises(store.MeshError) as excinfo:
        store.MeshService(services).inject_sim(**{"from": "!n1", "text": "x"})
    assert excinfo.value.reason == "not_sim"


def test_unknown_transport_returns_toolerror_not_raise(tmp_path):
    tools = submodule("tools")
    store = submodule("store")
    services = _services(tmp_path, transport="bogus")
    assert _reason(tools.send(services, tools.SendParams(to="^all", text="x"))) == "bad_transport"
    assert _reason(tools.status(services)) == "bad_transport"
    assert _reason(tools.nodes(services)) == "bad_transport"
    assert _reason(tools.channels(services)) == "bad_transport"
    with pytest.raises(store.MeshError) as excinfo:
        store.MeshService(services)
    assert excinfo.value.reason == "bad_transport"


def test_tcp_without_library_records_failed_send(tmp_path):
    tools = submodule("tools")
    transports = submodule("transports")
    if transports.library_available():
        pytest.skip("meshtastic library installed; tcp send would dial the fake host")
    services = _services(tmp_path, transport="tcp", tcp_host="127.0.0.1")
    status = tools.status(services)
    assert status["transport"] == "tcp" and status["transport_available"] is False
    assert status["library_installed"] is False
    result = tools.send(services, tools.SendParams(to="^all", text="offline"))
    assert result["ok"] is False and result["message"]["status"] == "failed" and result.get("error")
