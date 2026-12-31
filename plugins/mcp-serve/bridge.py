"""Eva MCP server — expose a profile's conversations as MCP tools (``eva mcp-serve``).

A stdio MCP server letting an MCP client (Claude Code, Cursor, Codex, ...) list the serving
profile's conversations, read their history and poll live message events. Client config:
``{"mcpServers": {"eva": {"command": "eva", "args": ["mcp-serve"]}}}``.

Everything goes through ``hermes_sdk``'s ``Services`` only: :attr:`Services.sessions` (the
profile's ``SessionReader``) for listings, transcripts, token usage and the event poller. The
plugin imports no Eva internals, reads no profile files and runs no subprocesses.

Not served in this SDK build — the plugin API has no seam for them (see README "What is not
served"):

* ``messages_send`` — sending to a platform chat target lives in the gateway's outbound sender
  (``gateway.outbound.send.send_message_tool`` before the SDK); ``Services`` has no send method
  and ``ctx.session.post`` reaches only the chat of the session a call serves, not an arbitrary
  target.
* ``channels_list`` — the gateway's ``channel_directory.json`` and routing index are not
  exposed; ``SessionReader`` keys a conversation by ``session_id`` and reports its source
  (platform), title and preview only.
* ``--tools`` / ``--tools-only`` — Eva's tool input schemas are not exposed
  (``services.inventory()`` lists tool names, toolsets and descriptions) and
  ``services.tools.call`` only works inside a running tool call, so an MCP client cannot be
  handed Eva's tools from here.

Conversation keys are ``session_id`` values (the pre-SDK plugin keyed by ``session_key``).
Event cursors keep the old ``message_id * 1024`` encoding, so a cursor a client saved from the
old server still names the same message id.
"""

import functools
import inspect
import json
import logging
import re
import sys
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime

logger = logging.getLogger("eva.mcp_serve")

# --- Helpers -----------------------------------------------------------------

_MEDIA_RE = re.compile(r'MEDIA:\s*(?:"([^"\r\n]+)"|(\S+))')

# Rows scanned per conversations_list call when filtering by platform or search text.
_SCAN_LIMIT = 1000


def _iso(ts) -> str:
    """ISO 8601 text for an epoch timestamp, or "" when it is absent."""
    try:
        return datetime.fromtimestamp(float(ts)).isoformat() if ts else ""
    except (TypeError, ValueError, OSError, OverflowError):
        return ""


def _coerce_int(value, *, default: int, minimum: int, maximum: int) -> int:
    """Clamped int for MCP tool boundaries; *default* when the client sent an unconvertible value."""
    try:
        coerced = int(value)
    except (TypeError, ValueError):
        coerced = default
    return max(minimum, min(coerced, maximum))


def _platform_matches(wanted, actual: str) -> bool:
    return not wanted or (actual or "").lower() == str(wanted).lower()


def _message_id(msg) -> int:
    try:
        return int(msg.message_id or 0)
    except (TypeError, ValueError):
        return 0


# --- Event Bridge — polls the session store for new messages, maintains the queue ---

QUEUE_LIMIT = 1000
# One tick opens the profile's session store, so it is slower than the old state.db poll.
POLL_INTERVAL = 1.0
# A message's cursor is its session-store message id times this, so every mcp-serve process and
# every restart agree on it (same encoding as the pre-SDK plugin: stored client cursors stay valid).
_CURSOR_SLOTS = 1024
# A new message makes its conversation the most recently active one, so the newest page of
# conversations always holds every conversation that can have a new message.
_POLL_SESSIONS = 25
_POLL_ROWS = 50
# Conversations read at launch to find the newest message id for the event baseline.
_BASELINE_SESSIONS = 5


@dataclass
class QueueEvent:
    """An event in the bridge's in-memory queue."""

    cursor: int
    type: str  # "message"
    session_id: str = ""
    data: dict = field(default_factory=dict)

    def as_dict(self) -> dict:
        return {"cursor": self.cursor, "type": self.type, "session_id": self.session_id, **self.data}


def _message_event(msg, session_id: str) -> QueueEvent:
    return QueueEvent(_message_id(msg) * _CURSOR_SLOTS, "message", session_id, {
        "role": msg.role,
        "content": (msg.text or "")[:500],
        "timestamp": _iso(msg.timestamp),
        "message_id": str(msg.message_id or ""),
    })


def _deliverable(msg) -> bool:
    """A message the bridge emits as an event: a user or assistant row with text."""
    return msg.role in {"user", "assistant"} and bool((msg.text or "").strip())


class EventBridge:
    """Background poller watching the profile's session store for new messages, feeding an
    in-memory event queue with waiter support."""

    def __init__(self, services):
        self.services = services
        self._queue: list[QueueEvent] = []
        self._cursor = 0
        self._lock = threading.Lock()
        self._new_event = threading.Event()
        self._running = False
        self._thread: threading.Thread | None = None
        self._last_id = 0  # newest message id delivered or baselined
        self._launch_id = 0  # cursors from before this id are answered from the store, not the queue
        self._baselined = False  # prime() ran: history up to launch is marked seen
        self._stopped = False  # stop() is final: nothing restarts the poller afterwards
        self._auto_start = False  # armed by run_mcp_server: the first events call starts the poll thread
        self._start_lock = threading.Lock()

    # -- session store reads (never raise into the MCP wire) --

    def _newest_sessions(self, session_id: str | None = None) -> tuple:
        try:
            if session_id:
                info = self.services.sessions.get(session_id)
                return (info,) if info is not None else ()
            return tuple(self.services.sessions.list(limit=_POLL_SESSIONS))
        except Exception as exc:
            logger.debug("EventBridge: session listing failed: %s", exc)
            return ()

    def _rows(self, session_id: str, limit: int | None = None) -> tuple:
        try:
            return tuple(self.services.sessions.transcript(session_id, limit=limit))
        except Exception as exc:
            logger.debug("EventBridge: transcript read failed for %s: %s", session_id, exc)
            return ()

    # -- lifecycle --

    def prime(self) -> None:
        """Baseline at launch WITHOUT starting the poll thread. Messages that arrive after launch
        stay deliverable; the thread, when ensure_started() launches it on first use, delivers
        everything newer than this baseline."""
        if not self._baselined:
            self._establish_baseline()
            self._baselined = True

    def ensure_started(self) -> None:
        """Start the poll thread on the first events_poll / events_wait. Idempotent and
        thread-safe; a no-op after stop()."""
        if not self._auto_start or self._running or self._stopped:
            return
        with self._start_lock:
            if not self._running and not self._stopped:
                self.prime()
                # One poll on the caller's thread first, so this very call already sees messages
                # that arrived after launch.
                try:
                    self._poll_once()
                except Exception as exc:
                    logger.debug("EventBridge first-use poll error: %s", exc)
                self.start()

    def start(self) -> None:
        """Start the background polling thread."""
        if self._running:
            return
        self.prime()
        self._running = True
        self._thread = threading.Thread(target=self._poll_loop, daemon=True)
        self._thread.start()
        logger.debug("EventBridge started")

    def stop(self) -> None:
        """Stop the background polling thread and wake any waiters."""
        self._stopped = True
        self._running = False
        self._new_event.set()
        if self._thread:
            self._thread.join(timeout=5)
        logger.debug("EventBridge stopped")

    # -- queue / cursors --

    def _matching(self, after_cursor: int, session_id: str | None, limit: int) -> list[dict]:
        with self._lock:
            return [e.as_dict() for e in self._queue
                    if e.cursor > after_cursor and (not session_id or e.session_id == session_id)][:limit]

    def _from_store(self, after_cursor: int, session_id: str | None, limit: int) -> tuple[list[dict], int]:
        """Answer a cursor from before this process launched (a restart, or another mcp-serve
        process) from the session store, up to the launch baseline; the queue holds only what came
        after. A cursor below one slot (0, or one from an old per-process counter) means "since
        launch", so it never replays history."""
        after_id = after_cursor // _CURSOR_SLOTS
        if not 0 < after_id < self._launch_id:
            return [], after_cursor
        events = []
        for info in self._newest_sessions(session_id):
            for msg in self._rows(info.session_id, limit=None):
                msg_id = _message_id(msg)
                if msg_id <= after_id or msg_id > self._launch_id or not _deliverable(msg):
                    continue
                events.append(_message_event(msg, info.session_id))
        events = sorted(events, key=lambda e: e.cursor)[:limit]
        if not events:
            return [], self._launch_id * _CURSOR_SLOTS
        return [e.as_dict() for e in events], after_cursor

    def poll_events(self, after_cursor: int = 0, session_id: str | None = None, limit: int = 20) -> dict:
        """Return events since after_cursor, optionally filtered by session_id."""
        events, after_cursor = self._from_store(after_cursor, session_id, limit)
        if not events:
            events = self._matching(after_cursor, session_id, limit)
        return {"events": events, "next_cursor": events[-1]["cursor"] if events else after_cursor}

    def wait_for_event(self, after_cursor: int = 0, session_id: str | None = None,
                       timeout_ms: int = 30000) -> dict | None:
        """Block until a matching event arrives or timeout expires."""
        missed, after_cursor = self._from_store(after_cursor, session_id, 1)
        if missed:
            return missed[0]
        found = self._matching(after_cursor, session_id, 1)
        if found:
            return found[0]
        deadline = time.monotonic() + (timeout_ms / 1000.0)
        while time.monotonic() < deadline:
            # Clear BEFORE the queue check so an enqueue between the check and the clear cannot be
            # lost (the Event would be set and immediately erased, and this waiter would sleep through).
            self._new_event.clear()
            found = self._matching(after_cursor, session_id, 1)
            if found:
                return found[0]
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            self._new_event.wait(timeout=min(remaining, POLL_INTERVAL))
        return None

    def _enqueue(self, event: QueueEvent) -> None:
        """Add an event to the queue (trimmed to QUEUE_LIMIT) and wake any waiters."""
        with self._lock:
            event.cursor = max(event.cursor, self._cursor + 1)
            self._cursor = event.cursor
            self._queue.append(event)
            while len(self._queue) > QUEUE_LIMIT:
                self._queue.pop(0)
        self._new_event.set()

    # -- polling --

    def _establish_baseline(self) -> None:
        """Record the newest message id WITHOUT emitting events."""
        latest = 0
        # The newest message id sits in the most recently active conversations; read the newest
        # rows of a few of them so an empty newest session cannot hide it.
        for info in self._newest_sessions()[:_BASELINE_SESSIONS]:
            for msg in self._rows(info.session_id, limit=1):
                latest = max(latest, _message_id(msg))
        self._last_id = self._launch_id = latest
        with self._lock:
            self._cursor = max(self._cursor, latest * _CURSOR_SLOTS)

    def _poll_loop(self) -> None:
        """Background loop: poll the session store for new messages."""
        while self._running:
            try:
                self._poll_once()
            except Exception as exc:
                logger.debug("EventBridge poll error: %s", exc)
            time.sleep(POLL_INTERVAL)

    def _poll_once(self) -> None:
        """Check the newest conversations for messages newer than the last delivered id."""
        events = []
        upto = self._last_id
        for info in self._newest_sessions():
            for msg in self._rows(info.session_id, limit=_POLL_ROWS):
                msg_id = _message_id(msg)
                upto = max(upto, msg_id)
                if msg_id <= self._last_id or not _deliverable(msg):
                    continue
                events.append(_message_event(msg, info.session_id))
        for event in sorted(events, key=lambda e: e.cursor):
            self._enqueue(event)
        self._last_id = max(self._last_id, upto)


# --- MCP Server ---------------------------------------------------------------


class _ToolHandlers:
    """The MCP tool handlers; each method named in _TOOL_NAMES is registered as one tool.

    Method docstrings are the wire-format tool descriptions and signatures the input schemas —
    do not reword or reflow them.
    """

    def __init__(self, services, bridge: EventBridge):
        self.services = services
        self.bridge = bridge

    def conversations_list(self, platform: str | None = None, limit: int = 50, search: str | None = None) -> str:
        """List this profile's stored conversations, most recently active first.

        Returns conversations with their session IDs (needed for messages_read and the
        other tools), platform (the session's source: telegram, discord, cli, ...),
        title, message count and last activity time.

        Args:
            platform: Filter by platform name (telegram, discord, slack, cli, etc.)
            limit: Maximum number of conversations to return (default 50, max 200)
            search: Optional text to filter conversations by title, preview or session ID
        """
        limit = _coerce_int(limit, default=50, minimum=1, maximum=200)
        search_lower = search.lower() if search else ""
        conversations = []
        offset = 0
        scanned = 0
        while len(conversations) < limit and scanned < _SCAN_LIMIT:
            page = self.services.sessions.list(limit=100, offset=offset, include_preview=True)
            if not page:
                break
            for info in page:
                scanned += 1
                if not _platform_matches(platform, info.source):
                    continue
                if search_lower and not any(
                    search_lower in (value or "").lower()
                    for value in (info.title, info.preview, info.session_id)
                ):
                    continue
                conversations.append({
                    "session_id": info.session_id, "platform": info.source,
                    "title": info.title or "", "model": info.model or "",
                    "message_count": info.message_count,
                    "created_at": _iso(info.started_at),
                    "updated_at": _iso(info.last_active or info.started_at),
                    "preview": info.preview or "",
                })
                if len(conversations) >= limit:
                    break
            if len(page) < 100:
                break
            offset += len(page)
        return json.dumps({"count": len(conversations), "conversations": conversations}, indent=2)

    def conversation_get(self, session_id: str) -> str:
        """Get detailed info about one conversation by its session ID.

        Args:
            session_id: The session ID from conversations_list
        """
        info = self.services.sessions.get(session_id)
        if info is None:
            return json.dumps({"error": f"Conversation not found: {session_id}"})
        usage = self.services.sessions.usage(session_id)
        input_tokens = usage.input_tokens if usage else 0
        output_tokens = usage.output_tokens if usage else 0
        return json.dumps({
            "session_id": info.session_id, "platform": info.source,
            "title": info.title or "", "model": info.model or "",
            "message_count": info.message_count, "tool_call_count": info.tool_call_count,
            "preview": info.preview or "", "parent_session_id": info.parent_session_id or "",
            "created_at": _iso(info.started_at),
            "updated_at": _iso(info.last_active or info.started_at),
            "ended_at": _iso(info.ended_at),
            "input_tokens": input_tokens, "output_tokens": output_tokens,
            "total_tokens": input_tokens + output_tokens,
        }, indent=2)

    def messages_read(self, session_id: str, limit: int = 50) -> str:
        """Read recent messages from a conversation.

        Returns the message history in chronological order with role, content,
        and timestamp for each user or assistant message.

        Args:
            session_id: The session ID from conversations_list
            limit: Maximum number of messages to return (default 50, most recent, max 200)
        """
        limit = _coerce_int(limit, default=50, minimum=1, maximum=200)
        if self.services.sessions.get(session_id) is None:
            return json.dumps({"error": f"Conversation not found: {session_id}"})
        filtered = []
        for row in self.services.sessions.transcript(session_id):
            if row.role not in {"user", "assistant"} or not (row.text or "").strip():
                continue
            filtered.append({
                "id": str(row.message_id or ""), "role": row.role,
                "content": row.text[:2000], "timestamp": _iso(row.timestamp),
            })
        messages = filtered[-limit:]
        return json.dumps({"session_id": session_id, "count": len(messages),
                           "total_in_session": len(filtered), "messages": messages}, indent=2)

    def attachments_fetch(self, session_id: str, message_id: str) -> str:
        """List the file attachments referenced by a message in a conversation.

        Reports the MEDIA: references in the message text (MEDIA:/path, or
        MEDIA:"/path with spaces"). Eva's SDK session reader returns message
        text only, so a picture sent without a caption does not appear here.

        Args:
            session_id: The session ID from conversations_list
            message_id: The message ID from messages_read
        """
        if self.services.sessions.get(session_id) is None:
            return json.dumps({"error": f"Conversation not found: {session_id}"})
        rows = self.services.sessions.transcript(session_id)
        target = next((row for row in rows if str(row.message_id or "") == str(message_id)), None)
        if target is None:
            return json.dumps({"error": f"Message not found: {message_id}"})
        attachments = [{"type": "media", "path": match.group(1) or match.group(2)}
                       for match in _MEDIA_RE.finditer(target.text or "")]
        return json.dumps({"message_id": str(message_id), "count": len(attachments),
                           "attachments": attachments}, indent=2)

    def events_poll(self, after_cursor: int = 0, session_id: str | None = None, limit: int = 20) -> str:
        """Poll for new conversation events since a cursor position.

        Returns events that have occurred since the given cursor. Use the
        returned next_cursor value for subsequent polls.

        Event types: message

        Args:
            after_cursor: Return events after this cursor (0 for all)
            session_id: Optional filter to one conversation
            limit: Maximum events to return (default 20, max 200)
        """
        after_cursor = _coerce_int(after_cursor, default=0, minimum=0, maximum=10**18)
        limit = _coerce_int(limit, default=20, minimum=1, maximum=200)
        self.bridge.ensure_started()
        result = self.bridge.poll_events(after_cursor=after_cursor, session_id=session_id, limit=limit)
        return json.dumps(result, indent=2)

    def events_wait(self, after_cursor: int = 0, session_id: str | None = None, timeout_ms: int = 30000) -> str:
        """Wait for the next conversation event (long-poll).

        Blocks until a matching event arrives or the timeout expires.
        Use this for near-real-time event delivery without polling.

        Args:
            after_cursor: Wait for events after this cursor
            session_id: Optional filter to one conversation
            timeout_ms: Maximum wait time in milliseconds (default 30000, max 300000)
        """
        after_cursor = _coerce_int(after_cursor, default=0, minimum=0, maximum=10**18)
        timeout_ms = _coerce_int(timeout_ms, default=30000, minimum=0, maximum=300000)  # cap 5 min
        self.bridge.ensure_started()
        event = self.bridge.wait_for_event(after_cursor=after_cursor, session_id=session_id, timeout_ms=timeout_ms)
        return json.dumps({"event": event} if event else {"event": None, "reason": "timeout"}, indent=2)


# Registration order == list_tools order (wire format).
_TOOL_NAMES = (
    "conversations_list", "conversation_get", "messages_read", "attachments_fetch",
    "events_poll", "events_wait",
)

_INSTRUCTIONS = (
    "Eva Agent conversation bridge. Use these tools to read this profile's "
    "conversations: list sessions, read their messages and poll new message events."
)

# MCP protocol revisions this stdio server speaks; the newest is offered by default.
PROTOCOL_VERSIONS = ("2025-06-18", "2025-03-26", "2024-11-05")
_SERVER_NAME = "eva"
_SERVER_VERSION = "1.3.0"

_SCHEMA_TYPES = {str: "string", int: "integer", float: "number", bool: "boolean"}


def tool_input_schema(fn) -> dict:
    """JSON Schema object for a handler's keyword arguments (docstring stays the description)."""
    sig = inspect.signature(fn)
    properties: dict = {}
    required: list[str] = []
    for name, param in sig.parameters.items():
        if name == "self":
            continue
        annotation = param.annotation if param.annotation is not inspect.Parameter.empty else str
        nullable = False
        if type(None) in getattr(annotation, "__args__", ()):
            inner = [arg for arg in annotation.__args__ if arg is not type(None)]
            if len(inner) == 1:
                annotation = inner[0]
                nullable = True
        prop: dict = {"type": _SCHEMA_TYPES.get(annotation, "string")}
        if nullable:
            prop["type"] = [prop["type"], "null"]
        properties[name] = prop
        if param.default is inspect.Parameter.empty:
            required.append(name)
    schema: dict = {"type": "object", "properties": properties, "additionalProperties": False}
    if required:
        schema["required"] = required
    return schema


def _guarded(fn):
    """Turn an unexpected handler exception into an error payload instead of a server crash."""

    @functools.wraps(fn)
    def _wrapped(*args, **kwargs):
        try:
            return fn(*args, **kwargs)
        except Exception as exc:  # an MCP tool call reports the failure, it never kills the server
            logger.debug("MCP tool %s failed", getattr(fn, "__name__", "?"), exc_info=True)
            return json.dumps({"error": str(exc)})

    return _wrapped


def _error_response(msg_id, code: int, message: str) -> dict:
    return {"jsonrpc": "2.0", "id": msg_id, "error": {"code": code, "message": message}}


class EvaMcpServer:
    """Minimal MCP server over stdio: newline-delimited JSON-RPC 2.0, tools only.

    Written on the standard library only (no ``mcp`` package), so the server installs and runs
    the same on NetBSD, FreeBSD, Linux, macOS and Windows.
    """

    def __init__(self, services, event_bridge: EventBridge | None = None):
        self.handlers = _ToolHandlers(services, event_bridge or EventBridge(services))
        self._tools = []
        for name in _TOOL_NAMES:
            fn = getattr(self.handlers, name)
            self._tools.append({
                "name": name,
                "description": (fn.__doc__ or name).strip(),
                "inputSchema": tool_input_schema(fn),
            })

    def _call_tool(self, name: str, arguments: dict) -> dict:
        if name not in _TOOL_NAMES:
            raise LookupError(f"Unknown tool: {name}")
        fn = getattr(self.handlers, name)
        try:
            inspect.signature(fn).bind(**arguments)
        except TypeError as exc:
            raise ValueError(f"Invalid arguments for {name}: {exc}") from None
        result = _guarded(fn)(**arguments)
        text = result if isinstance(result, str) else json.dumps(result)
        is_error = False
        try:
            parsed = json.loads(text)
        except ValueError:
            parsed = None
        if isinstance(parsed, dict) and parsed.get("error"):
            is_error = True
        return {"content": [{"type": "text", "text": text}], "isError": is_error}

    def handle_message(self, message) -> dict | None:
        """Process one decoded JSON-RPC message; return the response, or None for notifications."""
        if not isinstance(message, dict):
            return _error_response(None, -32600, "Invalid Request")
        method = message.get("method")
        msg_id = message.get("id")
        is_notification = "id" not in message
        params = message.get("params")
        if not isinstance(params, dict):
            params = {}
        if method == "initialize":
            requested = params.get("protocolVersion")
            version = requested if requested in PROTOCOL_VERSIONS else PROTOCOL_VERSIONS[0]
            result = {
                "protocolVersion": version,
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": {"name": _SERVER_NAME, "version": _SERVER_VERSION},
                "instructions": _INSTRUCTIONS,
            }
        elif method == "ping":
            result = {}
        elif method == "tools/list":
            result = {"tools": self._tools}
        elif method == "tools/call":
            name = str(params.get("name") or "")
            arguments = params.get("arguments")
            if arguments is None:
                arguments = {}
            if not isinstance(arguments, dict):
                return _error_response(msg_id, -32602, "Invalid params: arguments must be an object")
            try:
                result = self._call_tool(name, arguments)
            except (LookupError, ValueError) as exc:
                return _error_response(msg_id, -32602, str(exc))
        elif method in ("notifications/initialized", "notifications/cancelled"):
            return None
        else:
            if is_notification:
                return None
            return _error_response(msg_id, -32601, f"Method not found: {method}")
        if is_notification:
            return None
        return {"jsonrpc": "2.0", "id": msg_id, "result": result}


def serve_stdio(services, *, verbose: bool = False, stream_in=None, stream_out=None) -> int:
    """Serve MCP on newline-delimited JSON-RPC 2.0 (stdio) until the client closes stdin."""
    logging.basicConfig(level=logging.DEBUG if verbose else logging.WARNING, stream=sys.stderr)
    logger.setLevel(logging.DEBUG if verbose else logging.INFO)
    stream_in = stream_in if stream_in is not None else sys.stdin
    stream_out = stream_out if stream_out is not None else sys.stdout
    bridge = EventBridge(services)
    bridge.prime()  # baseline now; the first events_poll / events_wait starts the poll thread
    bridge._auto_start = True
    server = EvaMcpServer(services, event_bridge=bridge)
    try:
        for raw in stream_in:
            line = raw.strip()
            if not line:
                continue
            try:
                message = json.loads(line)
            except ValueError:
                response = _error_response(None, -32700, "Parse error")
            else:
                response = server.handle_message(message)
            if response is not None:
                stream_out.write(json.dumps(response, ensure_ascii=False) + "\n")
                stream_out.flush()
    finally:
        bridge.stop()
    return 0


def run_mcp_server(services, verbose: bool = False):
    """Start the Eva MCP server on stdio and block until the client closes the connection."""
    from hermes_sdk import CliResult

    try:
        serve_stdio(services, verbose=verbose)
    except KeyboardInterrupt:
        pass
    return CliResult("", 0)
