"""Offline tests for the MCP Serve plugin (hermes_sdk TestHost and FakeServices; no network).

The MCP server is exercised in memory over the stdio JSON-RPC loop; the conversation reader is a
small in-memory ``SessionReader``, so no profile, gateway or database is touched.
"""

from __future__ import annotations

import importlib
import importlib.util
import json
import sys
import time
from dataclasses import replace
from pathlib import Path

import pytest

from hermes_sdk.commands import CliCommand
from hermes_sdk.services import SessionInfo, SessionMessage, SessionUsage
from hermes_sdk.testing import FakeServices, TestHost

ROOT = Path(__file__).resolve().parents[1]
PLUGIN_ID = "mcp-serve"
PACKAGE = "eva_mcp_serve_plugin"
CURSOR_SLOTS = 1024


def _plugin():
    if PACKAGE not in sys.modules:
        spec = importlib.util.spec_from_file_location(
            PACKAGE, ROOT / "__init__.py", submodule_search_locations=[str(ROOT)]
        )
        module = importlib.util.module_from_spec(spec)
        assert spec.loader is not None
        sys.modules[PACKAGE] = module
        spec.loader.exec_module(module)
    return sys.modules[PACKAGE]


def _bridge():
    _plugin()
    return importlib.import_module(f"{PACKAGE}.bridge")


def _info(session_id, source="telegram", title=None, *, started=1000.0, active=2000.0, count=2, preview=None):
    return SessionInfo(
        session_id=session_id, source=source, title=title, model="gpt-5",
        started_at=started, last_active=active, message_count=count, preview=preview,
    )


def _msg(role, text, timestamp, message_id, tool_name=None):
    return SessionMessage(
        role=role, text=text, timestamp=timestamp, tool_name=tool_name, message_id=str(message_id)
    )


class FakeSessions:
    """In-memory SessionReader: conversations by session_id, most recently active first."""

    def __init__(self, sessions=None, transcripts=None, *, usage=None, fail_list=False):
        self.rows = list(sessions or [])
        self.transcripts = {key: list(value) for key, value in (transcripts or {}).items()}
        self.usage_rows = dict(usage or {})
        self.fail_list = fail_list
        self.list_calls: list[tuple[int, int]] = []

    def append(self, session_id, message, *, last_active=None):
        """Record a new message row and bump the conversation's activity, as Eva's store does."""
        self.transcripts.setdefault(session_id, []).append(message)
        for index, info in enumerate(self.rows):
            if info.session_id == session_id:
                self.rows[index] = replace(
                    info,
                    last_active=last_active if last_active is not None else message.timestamp,
                    message_count=info.message_count + 1,
                )

    # -- SessionReader surface the plugin uses --

    def list(self, *, limit=20, offset=0, sources=None, exclude_sources=None, include_archived=False,
             include_hidden=False, include_internal=False, include_preview=False):
        if self.fail_list:
            raise RuntimeError("The profile's session store is unavailable")
        self.list_calls.append((limit, offset))
        ordered = sorted(self.rows, key=lambda info: info.last_active or info.started_at, reverse=True)
        return tuple(ordered[offset:offset + limit])

    def get(self, session_id):
        return next((info for info in self.rows if info.session_id == session_id), None)

    def transcript(self, session_id, *, limit=None, offset=0, view="display"):
        rows = self.transcripts.get(session_id, [])
        if limit is None:
            return tuple(rows[offset:])
        end = len(rows) - offset
        return tuple(rows[max(0, end - limit):end]) if end > 0 else ()

    def usage(self, session_id):
        return self.usage_rows.get(session_id)


def _chat():
    """Two conversations: a Telegram chat with a tool row and a media message, and a Discord chat."""
    fake = FakeSessions(
        [
            _info("s1", "telegram", "Team chat", started=1000.0, active=2000.0, count=4, preview="hi"),
            _info("s2", "discord", "Ops", started=1100.0, active=1900.0, count=1, preview="deploy now"),
        ],
        {
            "s1": [
                _msg("user", "hi", 1001.0, 1),
                _msg("assistant", "hello MEDIA:/tmp/shot.png", 1002.0, 2),
                _msg("tool", "search output", 1003.0, 3, tool_name="web_search"),
                _msg("user", "   ", 1004.0, 4),
            ],
            "s2": [_msg("user", "deploy now", 1901.0, 5)],
        },
        usage={"s1": SessionUsage("s1", "gpt-5", 2, 100, 50, 0, 0, 0, None)},
    )
    return fake


def _handlers(fake):
    bridge_mod = _bridge()
    services = FakeServices(sessions=fake).to_services()
    bridge = bridge_mod.EventBridge(services)
    return bridge_mod._ToolHandlers(services, bridge), bridge, services


# ── registration and CLI ───────────────────────────────────────────────────────


def test_registers_only_the_mcp_serve_cli_command():
    module = _plugin()
    assert module.plugin.tools == ()
    assert module.plugin.subscriptions == ()
    assert module.plugin.declarations() == {
        "provides_tools": [], "provides_middleware": [], "provides_hooks": [],
    }
    (command,) = module.plugin.extensions
    assert isinstance(command, CliCommand)
    assert command.name == "mcp-serve"
    assert [arg.name for arg in command.arguments] == [
        "--verbose", "--tools", "--tools-only", "--accept-hooks",
    ]
    assert all(arg.flag for arg in command.arguments)


def test_tools_and_tools_only_are_refused_with_an_explanation():
    module = _plugin()
    with TestHost(module.plugin, services=FakeServices(), plugin_id=PLUGIN_ID) as host:
        for argv in (["--tools"], ["--tools-only"], ["--tools", "--verbose", "--accept-hooks"]):
            result = host.run_command("mcp-serve", argv)
            assert result.status == 1
            assert "--tools" in result.text
            assert "services.inventory()" in result.text
            assert "services.tools.call" in result.text


# ── conversations_list / conversation_get ──────────────────────────────────────


def test_conversations_list_returns_session_ids_newest_first():
    fake = _chat()
    handlers, _bridge_obj, _services = _handlers(fake)
    payload = json.loads(handlers.conversations_list())
    assert payload["count"] == 2
    assert [c["session_id"] for c in payload["conversations"]] == ["s1", "s2"]
    first = payload["conversations"][0]
    assert first["platform"] == "telegram"
    assert first["title"] == "Team chat"
    assert first["preview"] == "hi"
    assert first["model"] == "gpt-5"
    assert first["message_count"] == 4
    assert first["updated_at"].startswith("1970-01-01T00:33:20")
    assert fake.list_calls[0] == (100, 0)  # the SDK list caps at 100 per page


def test_conversations_list_filters_by_platform_and_search():
    handlers, _bridge_obj, _services = _handlers(_chat())
    assert [c["session_id"] for c in json.loads(handlers.conversations_list(platform="discord"))["conversations"]] == ["s2"]
    assert [c["session_id"] for c in json.loads(handlers.conversations_list(platform="TELEGRAM"))["conversations"]] == ["s1"]
    assert json.loads(handlers.conversations_list(platform="slack"))["count"] == 0
    assert [c["session_id"] for c in json.loads(handlers.conversations_list(search="team"))["conversations"]] == ["s1"]
    assert [c["session_id"] for c in json.loads(handlers.conversations_list(search="deploy"))["conversations"]] == ["s2"]
    assert [c["session_id"] for c in json.loads(handlers.conversations_list(search="s2"))["conversations"]] == ["s2"]


def test_conversations_list_clamps_limit_and_pages_past_one_sdk_page():
    fake = FakeSessions([_info(f"s{i}", "cli", f"Chat {i}", active=2000.0 + i, count=1) for i in range(120)])
    handlers, _bridge_obj, _services = _handlers(fake)
    assert json.loads(handlers.conversations_list(limit=0))["count"] == 1
    assert json.loads(handlers.conversations_list(limit="abc"))["count"] == 50  # the default
    payload = json.loads(handlers.conversations_list(limit=110))
    assert payload["count"] == 110
    assert fake.list_calls[-2:] == [(100, 0), (100, 100)]


def test_conversation_get_reports_details_and_token_usage():
    handlers, _bridge_obj, _services = _handlers(_chat())
    payload = json.loads(handlers.conversation_get("s1"))
    assert payload["session_id"] == "s1"
    assert payload["platform"] == "telegram"
    assert payload["title"] == "Team chat"
    assert payload["message_count"] == 4
    assert (payload["input_tokens"], payload["output_tokens"], payload["total_tokens"]) == (100, 50, 150)


def test_conversation_get_unknown_session_is_an_error_payload():
    handlers, _bridge_obj, _services = _handlers(_chat())
    payload = json.loads(handlers.conversation_get("nope"))
    assert set(payload) == {"error"} and "Conversation not found: nope" in payload["error"]


# ── messages_read / attachments_fetch ─────────────────────────────────────────


def test_messages_read_returns_user_and_assistant_messages_in_order():
    handlers, _bridge_obj, _services = _handlers(_chat())
    payload = json.loads(handlers.messages_read("s1"))
    assert payload["session_id"] == "s1"
    assert payload["count"] == 2
    assert payload["total_in_session"] == 2
    assert [(m["id"], m["role"]) for m in payload["messages"]] == [("1", "user"), ("2", "assistant")]
    assert payload["messages"][1]["content"] == "hello MEDIA:/tmp/shot.png"
    assert payload["messages"][0]["timestamp"].startswith("1970-01-01T00:16:41")


def test_messages_read_limit_keeps_the_most_recent_messages():
    handlers, _bridge_obj, _services = _handlers(_chat())
    payload = json.loads(handlers.messages_read("s1", limit=1))
    assert [m["id"] for m in payload["messages"]] == ["2"]
    assert payload["count"] == 1 and payload["total_in_session"] == 2


def test_messages_read_truncates_long_content():
    fake = FakeSessions([_info("s1", "cli", "Long", count=1)], {"s1": [_msg("user", "x" * 2500, 1001.0, 1)]})
    handlers, _bridge_obj, _services = _handlers(fake)
    message = json.loads(handlers.messages_read("s1"))["messages"][0]
    assert len(message["content"]) == 2000


def test_messages_read_unknown_session_is_an_error_payload():
    handlers, _bridge_obj, _services = _handlers(_chat())
    assert "Conversation not found" in json.loads(handlers.messages_read("nope"))["error"]


def test_attachments_fetch_reports_media_references():
    fake = _chat()
    fake.append("s1", _msg("assistant", 'see MEDIA:"/tmp/my file.png" and MEDIA:/tmp/b.jpg', 1005.0, 6))
    handlers, _bridge_obj, _services = _handlers(fake)
    payload = json.loads(handlers.attachments_fetch("s1", "2"))
    assert payload["count"] == 1
    assert payload["attachments"] == [{"type": "media", "path": "/tmp/shot.png"}]
    quoted = json.loads(handlers.attachments_fetch("s1", "6"))
    assert [a["path"] for a in quoted["attachments"]] == ["/tmp/my file.png", "/tmp/b.jpg"]


def test_attachments_fetch_unknown_message_or_session_is_an_error_payload():
    handlers, _bridge_obj, _services = _handlers(_chat())
    assert "Message not found" in json.loads(handlers.attachments_fetch("s1", "999"))["error"]
    assert "Conversation not found" in json.loads(handlers.attachments_fetch("nope", "1"))["error"]


# ── events_poll / events_wait ─────────────────────────────────────────────────


def test_events_poll_baselines_history_and_delivers_only_new_messages():
    fake = _chat()
    handlers, bridge, _services = _handlers(fake)
    bridge.prime()  # baseline at launch: messages up to here are history
    assert json.loads(handlers.events_poll(0))["events"] == []

    fake.append("s2", _msg("assistant", "done", 2001.0, 6))
    bridge._poll_once()
    payload = json.loads(handlers.events_poll(0))
    (event,) = payload["events"]
    assert event["session_id"] == "s2"
    assert event["type"] == "message"
    assert event["message_id"] == "6"
    assert event["role"] == "assistant"
    assert event["content"] == "done"
    assert event["cursor"] == 6 * CURSOR_SLOTS
    assert payload["next_cursor"] == 6 * CURSOR_SLOTS

    # The cursor returned by the server sees nothing twice.
    assert json.loads(handlers.events_poll(payload["next_cursor"]))["events"] == []


def test_events_poll_skips_tool_and_empty_messages():
    fake = _chat()
    handlers, bridge, _services = _handlers(fake)
    bridge.prime()
    fake.append("s1", _msg("tool", "output", 2001.0, 6, tool_name="web_search"))
    fake.append("s1", _msg("user", "  ", 2002.0, 7))
    bridge._poll_once()
    assert json.loads(handlers.events_poll(0))["events"] == []
    fake.append("s1", _msg("user", "real question", 2003.0, 8))
    bridge._poll_once()
    events = json.loads(handlers.events_poll(0))["events"]
    assert [e["message_id"] for e in events] == ["8"]


def test_events_poll_filters_by_session_id():
    fake = _chat()
    handlers, bridge, _services = _handlers(fake)
    bridge.prime()
    fake.append("s1", _msg("user", "in s1", 2001.0, 6))
    fake.append("s2", _msg("user", "in s2", 2002.0, 7))
    bridge._poll_once()
    filtered = json.loads(handlers.events_poll(0, session_id="s1"))["events"]
    assert [(e["session_id"], e["message_id"]) for e in filtered] == [("s1", "6")]


def test_events_poll_answers_a_pre_launch_cursor_from_the_store():
    fake = FakeSessions(
        [_info("s1", "telegram", "History", count=5)],
        {"s1": [_msg("user" if i % 2 else "assistant", f"message {i}", 1000.0 + i, i) for i in range(1, 6)]},
    )
    handlers, bridge, _services = _handlers(fake)
    bridge.prime()  # baseline = message 5
    payload = json.loads(handlers.events_poll(1 * CURSOR_SLOTS))
    assert [e["message_id"] for e in payload["events"]] == ["2", "3", "4", "5"]
    assert payload["next_cursor"] == 5 * CURSOR_SLOTS
    # A cursor at or after the baseline is not answered from the store.
    assert json.loads(handlers.events_poll(5 * CURSOR_SLOTS))["events"] == []


def test_events_wait_returns_a_queued_event_or_times_out():
    fake = _chat()
    handlers, bridge, _services = _handlers(fake)
    bridge.prime()
    timed_out = json.loads(handlers.events_wait(0, timeout_ms=0))
    assert timed_out == {"event": None, "reason": "timeout"}

    fake.append("s2", _msg("user", "ping", 2001.0, 6))
    bridge._poll_once()
    payload = json.loads(handlers.events_wait(0, timeout_ms=0))
    assert payload["event"]["message_id"] == "6"
    assert payload["event"]["content"] == "ping"


def test_event_poller_thread_starts_on_the_first_events_call():
    fake = _chat()
    handlers, bridge, _services = _handlers(fake)
    bridge._auto_start = True
    bridge.prime()
    try:
        assert json.loads(handlers.events_poll(0))["events"] == []
        assert bridge._thread is not None and bridge._thread.is_alive()
        fake.append("s2", _msg("user", "live one", 2001.0, 6))
        event = None
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline and event is None:
            event = json.loads(handlers.events_wait(0, timeout_ms=200))["event"]
        assert event is not None and event["message_id"] == "6"
    finally:
        bridge.stop()
        assert bridge._thread is not None and not bridge._thread.is_alive()


# ── MCP wire (stdio JSON-RPC 2.0, stdlib only) ─────────────────────────────────


def _server(services=None):
    bridge_mod = _bridge()
    services = services or FakeServices(sessions=_chat()).to_services()
    return bridge_mod.EvaMcpServer(services)


def _rpc(server, method, params=None, msg_id=1):
    msg = {"jsonrpc": "2.0", "id": msg_id, "method": method}
    if params is not None:
        msg["params"] = params
    return server.handle_message(msg)


def _tool(server, name, arguments=None, msg_id=1):
    return _rpc(server, "tools/call", {"name": name, "arguments": arguments or {}}, msg_id)


def test_mcp_server_serves_the_read_bridge_and_not_send_or_channels():
    server = _server()
    init = _rpc(server, "initialize", {"protocolVersion": "2025-06-18", "capabilities": {},
                                       "clientInfo": {"name": "test", "version": "1"}})
    assert init["result"]["protocolVersion"] == "2025-06-18"
    assert init["result"]["serverInfo"]["name"] == "eva"
    assert init["result"]["capabilities"]["tools"] == {"listChanged": False}
    assert "conversations" in init["result"]["instructions"]
    assert server.handle_message({"jsonrpc": "2.0", "method": "notifications/initialized"}) is None
    tools = _rpc(server, "tools/list")["result"]["tools"]
    assert [tool["name"] for tool in tools] == [
        "conversations_list", "conversation_get", "messages_read", "attachments_fetch",
        "events_poll", "events_wait",
    ]
    assert all(tool["inputSchema"]["type"] == "object" for tool in tools)
    assert "session_id" in tools[1]["inputSchema"]["required"]
    assert "limit" not in tools[1]["inputSchema"]["required"]
    assert "messages_send" not in [tool["name"] for tool in tools]
    assert "channels_list" not in [tool["name"] for tool in tools]


def test_initialize_negotiates_a_known_protocol_version():
    server = _server()
    older = _rpc(server, "initialize", {"protocolVersion": "2024-11-05"})
    assert older["result"]["protocolVersion"] == "2024-11-05"
    unknown = _rpc(server, "initialize", {"protocolVersion": "1999-01-01"})
    assert unknown["result"]["protocolVersion"] == "2025-06-18"


def test_mcp_tool_call_returns_json_and_errors_set_is_error():
    server = _server()
    listing = _tool(server, "conversations_list")["result"]
    assert listing["isError"] is False
    assert json.loads(listing["content"][0]["text"])["count"] == 2
    missing = _tool(server, "conversation_get", {"session_id": "nope"})["result"]
    assert missing["isError"] is True
    assert "Conversation not found" in json.loads(missing["content"][0]["text"])["error"]


def test_mcp_tool_call_reports_a_store_failure_as_an_error_payload():
    server = _server(FakeServices(sessions=FakeSessions(fail_list=True)).to_services())
    result = _tool(server, "conversations_list")["result"]
    assert result["isError"] is True
    assert "session store is unavailable" in json.loads(result["content"][0]["text"])["error"]


def test_unknown_tool_method_and_bad_params_are_jsonrpc_errors():
    server = _server()
    unknown_tool = _tool(server, "messages_send", {"platform": "x"})
    assert unknown_tool["error"]["code"] == -32602
    unknown_method = _rpc(server, "resources/list")
    assert unknown_method["error"]["code"] == -32601
    bad_args = _tool(server, "conversations_list", {"nosuch": 1})
    assert bad_args["error"]["code"] == -32602
    bad_args_type = _rpc(server, "tools/call", {"name": "conversations_list", "arguments": [1, 2]})
    assert bad_args_type["error"]["code"] == -32602
    assert _rpc(server, "ping")["result"] == {}


def test_stdio_loop_roundtrip_with_json_lines():
    import io

    bridge_mod = _bridge()
    services = FakeServices(sessions=_chat()).to_services()
    requests = [
        {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2024-11-05"}},
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
        {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
        {"jsonrpc": "2.0", "id": 3, "method": "tools/call",
         "params": {"name": "conversations_list", "arguments": {}}},
    ]
    in_stream = io.StringIO("\n".join(json.dumps(r) for r in requests) + "\nnot json\n")
    out_stream = io.StringIO()
    code = bridge_mod.serve_stdio(services, stream_in=in_stream, stream_out=out_stream)
    assert code == 0
    lines = [json.loads(line) for line in out_stream.getvalue().splitlines() if line.strip()]
    assert [line["id"] for line in lines] == [1, 2, 3, None]
    assert lines[0]["result"]["protocolVersion"] == "2024-11-05"
    assert [tool["name"] for tool in lines[1]["result"]["tools"]][:2] == [
        "conversations_list", "conversation_get"]
    assert json.loads(lines[2]["result"]["content"][0]["text"])["count"] == 2
    assert lines[3]["error"]["code"] == -32700
