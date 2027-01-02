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


PEER2 = "0123456789abcdef0123456789abcdef"


def _reason(result):
    assert isinstance(result, ToolError), result
    return result.details.get("reason")


@pytest.mark.parametrize("bad_hash", ["abcd", "a" * 15, "a" * 17, "a" * 65, "g" * 32, "z" * 32, ""])
def test_identity_add_rejects_bad_hash_formats(tmp_path, bad_hash):
    tools = submodule("tools")
    services = _services(tmp_path)
    result = tools.identities(services, tools.IdentitiesParams(action="add", identity=bad_hash, name="Bad"))
    assert _reason(result) == "bad_identity"
    assert tools.identities(services, tools.IdentitiesParams(action="list"))["count"] == 0


@pytest.mark.parametrize("good_hash", ["a" * 16, "b" * 32, "c" * 64])
def test_identity_add_accepts_even_hex_16_to_64(tmp_path, good_hash):
    tools = submodule("tools")
    services = _services(tmp_path)
    added = tools.identities(services, tools.IdentitiesParams(action="add", identity=good_hash, name="Ok"))
    assert any(i["hash"] == good_hash for i in added["identities"])


def test_identity_add_normalizes_case_and_updates_on_readd(tmp_path):
    tools = submodule("tools")
    services = _services(tmp_path)
    tools.identities(services, tools.IdentitiesParams(action="add", identity=PEER.upper(),
                                                      name="Field Radio", trusted=True))
    rows = tools.identities(services, tools.IdentitiesParams(action="list"))["identities"]
    assert rows[0]["hash"] == PEER and rows[0]["trusted"] is True
    tools.identities(services, tools.IdentitiesParams(action="add", identity=PEER, name="Renamed"))
    rows = tools.identities(services, tools.IdentitiesParams(action="list"))["identities"]
    assert len(rows) == 1
    assert rows[0]["display_name"] == "Renamed" and rows[0]["trusted"] is False


def test_identity_remove_rules(tmp_path):
    tools = submodule("tools")
    services = _services(tmp_path)
    assert _reason(tools.identities(services, tools.IdentitiesParams(
        action="remove", identity=PEER))) == "not_found"
    assert _reason(tools.identities(services, tools.IdentitiesParams(
        action="remove", identity="not-a-hash!"))) == "not_found"
    tools.identities(services, tools.IdentitiesParams(action="add", identity=PEER, name="Peer"))
    removed = tools.identities(services, tools.IdentitiesParams(action="remove", identity=PEER.upper()))
    assert all(i["hash"] != PEER for i in removed["identities"])
    # the local identity cannot be removed
    announced = tools.announce(services)
    assert _reason(tools.identities(services, tools.IdentitiesParams(
        action="remove", identity=announced["hash"]))) == "not_found"
    assert any(i["hash"] == announced["hash"] and i["local"]
               for i in tools.identities(services, tools.IdentitiesParams(action="list"))["identities"])


def test_announce_is_idempotent_and_uses_identity_name(tmp_path):
    tools = submodule("tools")
    services = _services(tmp_path, identity_name="field-eva")
    first = tools.announce(services)
    second = tools.announce(services)
    assert first["hash"] == second["hash"] and len(first["hash"]) == 32
    assert first["display_name"] == "field-eva" and first["transport"] == "sim"
    assert first["announced"] is False  # sim transport stores the local identity, nothing to announce on air
    rows = tools.identities(services, tools.IdentitiesParams(action="list"))["identities"]
    locals_ = [i for i in rows if i["local"]]
    assert len(locals_) == 1 and locals_[0]["hash"] == first["hash"]
    assert locals_[0]["trusted"] is True and rows[0]["local"] is True  # local sorts first
    assert tools.status(services)["identity"] == first["hash"]


def test_send_destination_resolution_and_refusals(tmp_path):
    tools = submodule("tools")
    services = _services(tmp_path)
    tools.identities(services, tools.IdentitiesParams(action="add", identity=PEER, name="Field Radio"))
    by_hash = tools.send(services, tools.SendParams(destination=PEER, body="hi"))
    assert by_hash["ok"] and by_hash["message"]["destination"] == PEER
    by_upper = tools.send(services, tools.SendParams(destination=PEER.upper(), body="hi"))
    assert by_upper["message"]["destination"] == PEER
    by_name = tools.send(services, tools.SendParams(destination="field radio", body="hi"))
    assert by_name["message"]["destination"] == PEER
    assert _reason(tools.send(services, tools.SendParams(destination="Unknown Node", body="x"))) == "bad_target"
    assert _reason(tools.send(services, tools.SendParams(destination="", body="x"))) == "bad_target"
    # odd-length hex is not a valid byte hash and must not resolve as a destination
    assert _reason(tools.send(services, tools.SendParams(destination="a" * 17, body="x"))) == "bad_target"
    assert _reason(tools.send(services, tools.SendParams(destination="abcd", body="x"))) == "bad_target"


def test_send_body_title_kind_and_priority_validation(tmp_path):
    tools = submodule("tools")
    store = submodule("store")
    services = _services(tmp_path)
    assert _reason(tools.send(services, tools.SendParams(destination=PEER, body="   "))) == "bad_message"
    assert _reason(tools.send(services, tools.SendParams(destination=PEER, body="x" * 4001))) == "bad_message"
    exact = tools.send(services, tools.SendParams(destination=PEER, body="x" * 4000, title="T" * 300))
    assert exact["ok"] and len(exact["message"]["title"]) == 200
    svc = store.RnsService(services)
    with pytest.raises(store.RnsError) as excinfo:
        svc.send(destination=PEER, body="x", kind="memo")
    assert excinfo.value.reason == "bad_kind"
    with pytest.raises(store.RnsError) as excinfo:
        svc.send(destination=PEER, body="x", priority="urgent")
    assert excinfo.value.reason == "bad_priority"
    with pytest.raises(Exception):
        tools.SendParams(destination=PEER, body="x", kind="memo")


def test_message_query_filters(tmp_path):
    tools = submodule("tools")
    store = submodule("store")
    services = _services(tmp_path)
    svc = store.RnsService(services)
    svc.ingest_incoming({"uid": "f1", "from": PEER, "body": "in alert", "kind": "alert", "at": 1000})
    svc.ingest_incoming({"uid": "f2", "from": PEER2, "body": "in text", "kind": "text", "at": 2000})
    tools.send(services, tools.SendParams(destination=PEER, body="out text", kind="text"))
    tools.send(services, tools.SendParams(destination=PEER, body="out cmd", kind="cmd", priority="high"))
    assert tools.messages(services, tools.MessagesParams(direction="in"))["count"] == 2
    assert tools.messages(services, tools.MessagesParams(direction="out"))["count"] == 2
    assert tools.messages(services, tools.MessagesParams(kind="cmd"))["count"] == 1
    assert tools.messages(services, tools.MessagesParams(status="received"))["count"] == 2
    assert tools.messages(services, tools.MessagesParams(status="sent"))["count"] == 2
    combined = tools.messages(services, tools.MessagesParams(direction="in", kind="alert"))
    assert combined["count"] == 1 and combined["messages"][0]["body"] == "in alert"
    since = tools.messages(services, tools.MessagesParams(since="1500"))
    assert since["count"] == 3 and all(m["at"] >= 1500 for m in since["messages"])
    since_iso = tools.messages(services, tools.MessagesParams(since="1970-01-01T00:25:00Z"))
    assert all(m["at"] >= 1500 for m in since_iso["messages"])
    first_in_id = [m for m in svc.messages(direction="in") if m["uid"] == "f1"][0]["id"]
    polled = tools.messages(services, tools.MessagesParams(since_id=first_in_id))
    assert first_in_id not in [m["id"] for m in polled["messages"]]
    assert [m["id"] for m in polled["messages"]] == sorted(m["id"] for m in polled["messages"])
    assert tools.messages(services, tools.MessagesParams(limit=1))["count"] == 1
    with pytest.raises(store.RnsError) as excinfo:
        svc.messages(direction="sideways")
    assert excinfo.value.reason == "bad_query"
    with pytest.raises(store.RnsError) as excinfo:
        svc.messages(since="not-a-time")
    assert excinfo.value.reason == "bad_query"
    with pytest.raises(store.RnsError) as excinfo:
        svc.message_get(99999)
    assert excinfo.value.reason == "not_found"


def test_send_learns_destination_identity_and_preserves_name(tmp_path):
    tools = submodule("tools")
    services = _services(tmp_path)
    sent = tools.send(services, tools.SendParams(destination=PEER, body="hello"))
    rows = tools.identities(services, tools.IdentitiesParams(action="list"))["identities"]
    learned = [i for i in rows if i["hash"] == PEER]
    assert len(learned) == 1 and learned[0]["display_name"] == "" and learned[0]["last_seen"] is not None
    assert sent["message"]["sender"] == tools.status(services)["identity"]
    tools.identities(services, tools.IdentitiesParams(action="add", identity=PEER, name="Field Radio"))
    tools.send(services, tools.SendParams(destination=PEER, body="again"))
    rows = tools.identities(services, tools.IdentitiesParams(action="list"))["identities"]
    assert [i for i in rows if i["hash"] == PEER][0]["display_name"] == "Field Radio"


def test_ingest_normalizes_sender_and_coerces_kind(tmp_path):
    tools = submodule("tools")
    store = submodule("store")
    services = _services(tmp_path)
    svc = store.RnsService(services)
    svc.ingest_incoming({"uid": "n1", "from": PEER.upper(), "body": "loud", "kind": "bogus"})
    rows = svc.messages(direction="in")
    assert rows[0]["sender"] == PEER and rows[0]["kind"] == "text" and rows[0]["status"] == "received"
    assert rows[0]["destination"] == svc.local_hash()


def test_status_counts_after_traffic(tmp_path):
    tools = submodule("tools")
    store = submodule("store")
    services = _services(tmp_path)
    store.RnsService(services).ingest_incoming({"uid": "s1", "from": PEER, "body": "in"})
    tools.send(services, tools.SendParams(destination=PEER, body="out"))
    status = tools.status(services)
    assert status["messages"] == {"in": 1, "out": 1}
    assert status["queued"] == 0 and status["failed"] == 0
    assert status["identities"] >= 1 and status["last_message_at"]
    assert status["transport_available"] is True  # sim transport is always available


def test_rns_announce_degrades_without_library(tmp_path):
    tools = submodule("tools")
    store = submodule("store")
    if store.library_available():
        pytest.skip("RNS/LXMF installed; missing-library path not applicable")
    services = _services(tmp_path, transport="rns")
    announced = tools.announce(services)
    assert announced["ok"] and announced["announced"] is False and "not installed" in announced["detail"]
    rows = tools.identities(services, tools.IdentitiesParams(action="list"))["identities"]
    assert any(i["hash"] == announced["hash"] and i["local"] for i in rows)


def test_unknown_transport_returns_toolerror_not_raise(tmp_path):
    tools = submodule("tools")
    store = submodule("store")
    services = _services(tmp_path, transport="bogus")
    assert _reason(tools.send(services, tools.SendParams(destination=PEER, body="x"))) == "bad_transport"
    assert _reason(tools.status(services)) == "bad_transport"
    assert _reason(tools.announce(services)) == "bad_transport"
    assert _reason(tools.identities(services, tools.IdentitiesParams(action="list"))) == "bad_transport"
    with pytest.raises(store.RnsError) as excinfo:
        store.RnsService(services)
    assert excinfo.value.reason == "bad_transport"


def test_bad_identity_action_rejected_at_store(tmp_path):
    store = submodule("store")
    services = _services(tmp_path)
    with pytest.raises(store.RnsError) as excinfo:
        store.RnsService(services).identities(action="bogus")
    assert excinfo.value.reason == "bad_action"
