"""Offline tests for the remote-node primitive: protocol, registry, server, client and node CLI.

No real socket is opened: ``websockets`` is replaced by fakes and the server's request handler is
driven directly with ``asyncio.run``.
"""

from __future__ import annotations

import asyncio
import json
import sys
import time
import types

import pytest

from hermes_sdk.testing import FakeServices, TestHost


# ── protocol ──────────────────────────────────────────────────────────────────

def test_protocol_encode_decode_roundtrip(plugin_module):
    proto = plugin_module.node.protocol
    msg = proto.make_request("ping", "tok", {"x": 1}, req_id="abc")
    raw = proto.encode(msg)
    assert proto.decode(raw) == msg
    assert proto.decode(raw.encode()) == msg


def test_protocol_rejects_malformed_and_bad_tokens(plugin_module):
    proto = plugin_module.node.protocol
    with pytest.raises(ValueError):
        proto.decode("not json")
    with pytest.raises(ValueError):
        proto.decode('{"type": "ping"}')
    with pytest.raises(ValueError):
        proto.make_request("nope", "tok", {})

    msg = proto.make_request("status", "secret", {})
    ok, reason = proto.validate_request(msg, "secret")
    assert ok is True and reason == ""
    bad = dict(msg, token="wrong")
    assert proto.validate_request(bad, "secret") == (False, "token mismatch")
    # Non-ASCII / lone surrogate tokens must fail closed, never raise.
    surrogate = dict(msg, token="\ud800")
    assert proto.validate_request(surrogate, "secret")[0] is False
    assert proto.validate_request(dict(msg, payload=[]), "secret")[0] is False
    assert proto.validate_request(dict(msg, type="evil"), "secret")[0] is False


# ── registry ──────────────────────────────────────────────────────────────────

def test_registry_add_get_remove_persists(plugin_module, tmp_path):
    NodeRegistry = plugin_module.node.registry.NodeRegistry
    p = tmp_path / "nodes.json"
    reg = NodeRegistry(p)
    reg.add("mac", "ws://mac.local:18789", "deadbeef")
    entry = NodeRegistry(p).get("mac")
    assert entry["name"] == "mac" and entry["url"] == "ws://mac.local:18789"
    assert entry["token"] == "deadbeef" and "added_at" in entry
    assert NodeRegistry(p).resolve(None)["name"] == "mac"  # sole registered node
    reg.add("win", "ws://win:1", "other")
    assert NodeRegistry(p).resolve(None) is None  # ambiguous with two nodes
    assert reg.remove("mac") is True
    assert reg.remove("mac") is False
    assert [n["name"] for n in NodeRegistry(p).list_all()] == ["win"]


def test_registry_tightens_permissive_file_to_0600(plugin_module, tmp_path):
    import os
    import stat

    NodeRegistry = plugin_module.node.registry.NodeRegistry
    p = tmp_path / "nodes.json"
    p.write_text('{"nodes": {}}', encoding="utf-8")
    p.chmod(0o644)
    old = os.umask(0o022)
    try:
        NodeRegistry(p).add("mac", "ws://mac.local:18789", "deadbeef")
    finally:
        os.umask(old)
    assert stat.S_IMODE(p.stat().st_mode) == 0o600


def test_registry_reads_legacy_nodes_file_until_next_write(plugin_module, tmp_path):
    NodeRegistry = plugin_module.node.registry.NodeRegistry
    legacy = tmp_path / "legacy" / "nodes.json"
    legacy.parent.mkdir()
    legacy.write_text(json.dumps({"nodes": {"old": {"url": "ws://old:1", "token": "t", "added_at": 1}}}))
    new = tmp_path / "new" / "nodes.json"
    reg = NodeRegistry(new, legacy_path=legacy)
    assert reg.get("old")["url"] == "ws://old:1"
    reg.add("mac", "ws://mac:1", "tok")
    saved = json.loads(new.read_text())["nodes"]
    assert set(saved) == {"old", "mac"}  # migrated on write


# ── server ────────────────────────────────────────────────────────────────────

def test_server_ensure_token_generates_persists_0600_and_reuses(plugin_module, tmp_path):
    import stat

    NodeServer = plugin_module.node.server.NodeServer
    p = tmp_path / "node_token.json"
    t1 = NodeServer(token_path=p).ensure_token()
    assert isinstance(t1, str) and len(t1) == 32
    assert NodeServer(token_path=p).ensure_token() == t1
    data = json.loads(p.read_text())
    assert data["token"] == t1 and "generated_at" in data
    assert stat.S_IMODE(p.stat().st_mode) == 0o600
    with pytest.raises(RuntimeError):
        NodeServer().ensure_token()  # no token path configured


def test_server_dispatches_ping_status_and_start_bot(plugin_module, tmp_path, monkeypatch):
    proto = plugin_module.node.protocol
    NodeServer = plugin_module.node.server.NodeServer
    pm = plugin_module.process_manager
    services = FakeServices(profile_home=tmp_path / "profile")
    node = NodeServer(token_path=tmp_path / "tok.json", services=services, display_name="mac-node")
    token = node.ensure_token()

    calls = []

    def fake_start(services_arg, **kwargs):
        calls.append((services_arg, kwargs))
        return {"ok": True, "pid": 1}

    monkeypatch.setattr(pm, "start", fake_start)

    bad = asyncio.run(node._handle_request(proto.make_request("status", "wrong", {})))
    assert bad["type"] == "error" and bad["error"] == "token mismatch"

    ping = asyncio.run(node._handle_request(proto.make_request("ping", token, {})))
    assert ping["type"] == "pong" and ping["payload"]["display_name"] == "mac-node"

    started = asyncio.run(node._handle_request(proto.make_request("start_bot", token, {
        "url": "https://meet.google.com/abc-defg-hij", "guest_name": "Bot", "mode": "realtime",
        "unexpected": "ignored",
    })))
    assert started["type"] == "response" and started["payload"]["ok"] is True
    assert calls[0][0] is services
    assert calls[0][1] == {"url": "https://meet.google.com/abc-defg-hij", "guest_name": "Bot"}

    unknown = asyncio.run(node._handle_request(proto.make_request("say", token, {"text": "hi"})))
    assert unknown["type"] == "response" and unknown["payload"]["enqueued"] is False
    services.dispose()


def test_server_answers_ping_while_a_slow_stop_runs(plugin_module, tmp_path, monkeypatch):
    proto = plugin_module.node.protocol
    NodeServer = plugin_module.node.server.NodeServer
    pm = plugin_module.process_manager
    services = FakeServices(profile_home=tmp_path / "profile")

    monkeypatch.setattr(pm, "stop", lambda services_arg, **kw: (time.sleep(0.4), {"ok": True})[1])
    node = NodeServer(token_path=tmp_path / "tok.json", services=services)
    tok = node.ensure_token()
    done = []

    async def call(kind):
        out = await node._handle_request(proto.make_request(kind, tok, {}))
        done.append(kind)
        return out

    async def main():
        stop_task = asyncio.create_task(call("stop"))
        await asyncio.sleep(0.05)
        await asyncio.wait_for(call("ping"), timeout=0.3)
        return await stop_task

    assert asyncio.run(main())["payload"] == {"ok": True}
    assert done == ["ping", "stop"]
    services.dispose()


# ── client ────────────────────────────────────────────────────────────────────

class _FakeWS:
    def __init__(self, reply_builder):
        self._reply_builder = reply_builder
        self.sent = []
        self.recv_timeouts = []

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def send(self, raw):
        self.sent.append(raw)

    def recv(self, timeout=None):
        self.recv_timeouts.append(timeout)
        return self._reply_builder(self.sent[-1])


def _install_fake_ws(monkeypatch, reply_builder):
    holder = {}

    def _connect(url, **kwargs):
        ws = _FakeWS(reply_builder)
        holder.update(ws=ws, url=url, kwargs=kwargs)
        return ws

    import websockets.sync.client as wsc  # real module: only connect is replaced

    monkeypatch.setattr(wsc, "connect", _connect)
    return holder


def test_client_rpc_envelope_and_response(plugin_module, monkeypatch):
    proto = plugin_module.node.protocol
    NodeClient = plugin_module.node.client.NodeClient

    def reply(raw_out):
        req = proto.decode(raw_out)
        return proto.encode(proto.make_response(req["id"], {"ok": True, "echo": req["type"]}))

    holder = _install_fake_ws(monkeypatch, reply)
    client = NodeClient("ws://remote:1", "tok123")
    out = client._rpc("ping", {"hello": 1})
    assert out == {"ok": True, "echo": "ping"}
    sent = json.loads(holder["ws"].sent[0])
    assert sent["type"] == "ping" and sent["token"] == "tok123"
    assert sent["payload"] == {"hello": 1} and sent["id"]
    assert holder["url"] == "ws://remote:1"


def test_client_waits_out_node_stop_deadline(plugin_module, monkeypatch):
    proto = plugin_module.node.protocol
    NodeClient = plugin_module.node.client.NodeClient

    def reply(raw_out):
        req = proto.decode(raw_out)
        return proto.encode(proto.make_response(req["id"], {"ok": True}))

    holder = _install_fake_ws(monkeypatch, reply)
    client = NodeClient("ws://remote:1", "tok123")
    waits = []
    for call in (client.stop, lambda: client.start_bot("https://meet.google.com/abc-defg-hij"), client.status):
        call()
        waits.append(holder["ws"].recv_timeouts[-1])
    assert waits[0] >= 15 and waits[1] >= 15  # stop, and start_bot (which stops a running bot first)
    assert waits[2] == 10.0


def test_client_error_envelope_raises(plugin_module, monkeypatch):
    proto = plugin_module.node.protocol
    NodeClient = plugin_module.node.client.NodeClient

    def reply(raw_out):
        req = proto.decode(raw_out)
        return proto.encode(proto.make_error(req["id"], "bad token"))

    _install_fake_ws(monkeypatch, reply)
    with pytest.raises(RuntimeError, match="node error: bad token"):
        NodeClient("ws://remote:1", "tok123").ping()


# ── node CLI (`eva meet node run`) ─────────────────────────────────────────────

def test_node_run_echoes_approve_hint_with_eva_command(plugin_module, tmp_path, monkeypatch):
    cli_mod = plugin_module.node.cli

    class _Server:
        def __init__(self, **kwargs):
            self.display_name = kwargs["display_name"]

        def ensure_token(self):
            return "tok123"

        async def serve(self):
            raise KeyboardInterrupt

    monkeypatch.setattr(cli_mod, "NodeServer", _Server)
    services = FakeServices(profile_home=tmp_path / "profile")
    host = TestHost(plugin_module.plugin, services=services, plugin_id="google-meet")
    with host:
        res = host.run_command("meet node run", ["--display-name", "my-mac"])
        echoed = list(host.echoed)
    assert res.status == 0
    joined = "\n".join(echoed)
    assert "display_name=my-mac" in joined
    assert "eva meet node approve <name> ws://<host>:18789 tok123" in joined
