"""Agent-facing tools for the google_meet plugin.

  meet_join        — join a Meet URL (locally, or on a remote node via node=<name>)
  meet_status      — bot liveness + transcript progress
  meet_transcript  — read the transcript (optional last-N)
  meet_leave       — signal the bot to leave cleanly
  meet_say         — speak text through the realtime bridge (mode='realtime' only)

Handlers take the profile's ``Services`` and the tool inputs as a dict; they return a result
dict on success or ``ToolError`` for an expected failure.
"""

from __future__ import annotations

import math
from typing import Any, Mapping, Optional

from hermes_sdk import ToolError

from . import browser_driver
from . import process_manager as pm


def check_meet_requirements() -> bool:
    """True when the plugin can run LOCALLY: a supported OS with a usable browser backend.

    Linux/macOS/Windows use Playwright when importable; NetBSD/FreeBSD use Selenium + the system
    Chromium/ChromeDriver. Remote-node operation only needs ``websockets``; handlers relax this
    gate when a node is addressed.
    """
    return browser_driver.platform_supported() and browser_driver.backend_available()


def resolve_node(services, node: str):
    """``(NodeClient, node_name)`` for *node* (``'auto'`` = the sole registered node), or ``(None, None)``."""
    from .node.client import NodeClient
    from .node.registry import NodeRegistry
    registry = NodeRegistry(pm.meetings_root(services) / "nodes.json",
                            legacy_path=pm.legacy_root(services) / "nodes.json")
    entry = registry.resolve(node if node != "auto" else None)
    if entry is None:
        return None, None
    return NodeClient(url=entry["url"], token=entry["token"]), entry.get("name")


def _result(res: Mapping[str, Any]) -> dict[str, Any] | ToolError:
    """Shape a process-manager / node reply as a tool result: ``success: true`` + the payload, or
    ``ToolError`` carrying the failure message and any machine-readable reason."""
    if res.get("ok"):
        return {"success": True, **res}
    message = str(res.get("error") or res.get("reason") or "meeting operation failed")
    details = {
        key: res[key] for key in ("reason", "meetingId", "stillAlive", "pid", "transcriptPath")
        if isinstance(res.get(key), (str, int, float, bool))
    }
    return ToolError(message, details)


def _dispatch(services, node: Optional[str], op: str, remote, local) -> dict[str, Any] | ToolError:
    """Run *remote(client)* on the addressed node, else *local()*; wrap as a tool result."""
    if not node:
        return _result(local())
    client, node_name = resolve_node(services, node)
    if client is None:
        return ToolError(f"no registered meet node matches {node!r} — "
                         "run `eva meet node approve <name> <url> <token>` first")
    try:
        res = remote(client)
    except Exception as e:
        return ToolError(f"remote node {op} failed: {e}", {"node": node_name} if node_name else {})
    return _result({**res, "node": node_name})


def handle_meet_join(services, args: Mapping[str, Any], *, session_id: Optional[str] = None):
    url = (args.get("url") or "").strip()
    if not url:
        return ToolError("url is required")
    mode = (args.get("mode") or "transcribe").strip().lower()
    if mode not in {"transcribe", "realtime"}:
        return ToolError(f"mode must be 'transcribe' or 'realtime' (got {mode!r})")
    duration = args.get("duration")
    if duration == "":  # models fill an unused optional string with ""
        duration = None
    if duration is not None:
        from .meet_bot import _parse_duration

        duration = str(duration)
        seconds = _parse_duration(duration)
        if seconds is None or not math.isfinite(seconds) or seconds <= 0:
            return ToolError("duration must be positive and finite (e.g. '30m', '2h', '90s'); omit it for no limit")
    use_saved_auth = args.get("use_saved_auth", False)
    if not isinstance(use_saved_auth, bool):
        return ToolError("use_saved_auth must be a boolean")
    node = args.get("node")
    if use_saved_auth and node:
        return ToolError("use_saved_auth is not supported with remote nodes yet — omit `node` to join locally")
    guest_name = (str(args.get("guest_name") or "").strip()
                  or pm.plugin_setting(services, "guest_name")
                  or pm.DEFAULT_GUEST_NAME)
    common: dict[str, Any] = dict(
        url=url, guest_name=guest_name,
        duration=duration,
        headed=bool(args.get("headed", False)), mode=mode)

    def _local():
        auth_state = None
        if use_saved_auth:
            auth_path = pm.auth_state_path(services)
            if not auth_path.is_file():
                return {"ok": False, "error": (
                    "use_saved_auth is true, but no saved Google auth state exists — "
                    "run `eva meet auth` first, or omit use_saved_auth to join as a guest.")}
            auth_state = str(auth_path)
        if not check_meet_requirements():
            return {"ok": False, "error": (
                "google_meet plugin prerequisites missing — install with `eva meet install` "
                f"({browser_driver.unavailable_reason()}).")}
        return pm.start(services, **common, auth_state=auth_state, session_id=session_id or None)

    return _dispatch(services, node, "start_bot", lambda c: c.start_bot(**common), _local)


def handle_meet_status(services, args: Mapping[str, Any]):
    return _dispatch(services, args.get("node"), "status", lambda c: c.status(),
                     lambda: pm.status(services))


def handle_meet_transcript(services, args: Mapping[str, Any]):
    try:
        last = int(args["last"]) if args.get("last") is not None else None
    except (TypeError, ValueError):
        last = None
    if last is not None and last < 1:
        last = None
    return _dispatch(services, args.get("node"), "transcript", lambda c: c.transcript(last=last),
                     lambda: pm.transcript(services, last=last))


def handle_meet_leave(services, args: Mapping[str, Any]):
    return _dispatch(services, args.get("node"), "stop", lambda c: c.stop(),
                     lambda: pm.stop(services, reason="agent called meet_leave"))


def handle_meet_say(services, args: Mapping[str, Any]):
    text = (args.get("text") or "").strip()
    if not text:
        return ToolError("text is required")
    return _dispatch(services, args.get("node"), "say", lambda c: c.say(text),
                     lambda: pm.enqueue_say(services, text))
