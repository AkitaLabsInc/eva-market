"""Sentinel Bridge for Eva — Path A post_tool_call hook and Path B store scanner into Sentinel."""
from __future__ import annotations

import traceback
from hermes_sdk import HookContext, Plugin, ToolCall
from hermes_sdk.hooks import tool
from hermes_sdk.snapshots import ToolFinished

from . import cli as _cli
from . import tools as _tools
from .store import BridgeStore, WATCHED_TOOLS
from .tools import DrainParams, EventsParams, PollParams, ScanParams

plugin = Plugin()
_cli.register(plugin)
TOOLSET = "bridge"


@plugin.on(tool.finished)
def bridge_on_tool_finished(ctx: HookContext, event: ToolFinished) -> None:
    """Path A: translate qualified perception tool results into Sentinel events."""
    try:
        if event.tool_name not in WATCHED_TOOLS:
            return
        if getattr(event, "status", None) not in (None, "ok", "success", "completed"):
            return
        result = event.result
        if not isinstance(result, (dict, str)):
            return
        store = BridgeStore(ctx.services)
        events = store.events_from_tool_result(event.tool_name, dict(event.args or {}), result)
        if not events:
            return
        queued = store.enqueue(events)
        ids = queued.get("ids") or []
        if ids:
            try:
                store.drain(limit=len(ids), ids=ids)
            except Exception as exc:  # noqa: BLE001 - keep queued for Path B
                store.record_error(f"hook drain: {type(exc).__name__}: {exc}")
    except Exception:  # noqa: BLE001 - hooks must never break the tool call
        try:
            BridgeStore(ctx.services).record_error(traceback.format_exc()[-400:])
        except Exception:
            pass


@plugin.tool(toolset=TOOLSET, emoji="🌉", summary="Bridge status and policy")
def sentinel_bridge_status(ctx: ToolCall) -> object:
    """Outbox counts, cursors, filters, last scan and last error."""
    return _tools.status(ctx.services)


@plugin.tool(toolset=TOOLSET, emoji="📬", summary="Inspect bridge outbox")
def sentinel_bridge_events(ctx: ToolCall, args: EventsParams) -> object:
    """List queued/delivered/failed events with their details."""
    return _tools.events(ctx.services, args)


@plugin.tool(toolset=TOOLSET, emoji="🔎", summary="Scan perception stores (Path B)")
def sentinel_bridge_scan(ctx: ToolCall, args: ScanParams) -> object:
    """Scan object/tracker/plate/face SQLite stores for new rows since cursors and queue events."""
    return _tools.scan(ctx.services, args)


@plugin.tool(toolset=TOOLSET, emoji="📤", summary="Deliver pending events")
def sentinel_bridge_drain(ctx: ToolCall, args: DrainParams) -> object:
    """Deliver pending outbox events to Sentinel via sentinel_emit (CLI fallback)."""
    return _tools.drain(ctx.services, args)


@plugin.tool(toolset=TOOLSET, emoji="🔄", summary="Scan and deliver")
def sentinel_bridge_poll(ctx: ToolCall, args: PollParams) -> object:
    """Path B runner: scan new perception rows then drain pending events."""
    return _tools.poll(ctx.services, args)
