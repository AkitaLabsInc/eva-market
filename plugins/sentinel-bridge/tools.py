"""Parameter models and handlers for the sentinel-bridge plugin."""
from __future__ import annotations

from hermes_sdk import Services, ToolError, ToolParams
from pydantic import Field

from .store import BridgeError, BridgeStore


class EventsParams(ToolParams):
    status: str | None = Field(default=None, description="pending, delivered, failed or dry_run.")
    limit: int = Field(default=50, description="Max outbox rows (1-500).")


class DrainParams(ToolParams):
    limit: int = Field(default=100, description="Max pending events to deliver (1-500).")


class ScanParams(ToolParams):
    max_pages: int = Field(default=25, description="Maximum scan pages across sources (1-200).")


class PollParams(ToolParams):
    max_pages: int = Field(default=25, description="Maximum scan pages across sources (1-200).")
    drain_limit: int = Field(default=100, description="Max pending events to deliver (1-500).")


def _error(exc: BridgeError) -> ToolError:
    return ToolError(str(exc), {"reason": exc.reason})


def _store(services: Services) -> BridgeStore:
    return BridgeStore(services)


def status(services: Services) -> object:
    return _store(services).status()


def events(services: Services, args: EventsParams) -> object:
    rows = _store(services).events(status=args.status, limit=args.limit)
    return {"count": len(rows), "events": rows}


def scan(services: Services, args: ScanParams) -> object:
    store = _store(services)
    try:
        result = store.scan(max_pages=max(1, min(int(args.max_pages or 25), 200)))
    except BridgeError as exc:
        return _error(exc)
    return result


def drain(services: Services, args: DrainParams) -> object:
    store = _store(services)
    try:
        return store.drain(limit=args.limit)
    except BridgeError as exc:
        return _error(exc)


def poll(services: Services, args: PollParams) -> object:
    store = _store(services)
    try:
        scan_result = store.scan(max_pages=max(1, min(int(args.max_pages or 25), 200)))
        drain_result = store.drain(limit=args.drain_limit)
    except BridgeError as exc:
        return _error(exc)
    return {"ok": True, "scanned": scan_result.get("scanned", 0),
            "pending_after_scan": scan_result.get("pending", 0),
            "delivered": drain_result.get("delivered", 0),
            "failed": drain_result.get("failed", 0)}
