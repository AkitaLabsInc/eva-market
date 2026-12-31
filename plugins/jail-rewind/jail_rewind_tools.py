"""Agent-facing tools for Jail Time Machine (ZFS snapshots for FreeBSD jails)."""

from __future__ import annotations

from typing import Any

from hermes_sdk import Services, ToolError, ToolParams
from pydantic import Field

from . import jail_rewind_service as svc
from .jail_core import JailError


class JailNameParams(ToolParams, extra="ignore"):
    jail: str = Field(description="Jail name")


class SnapshotParams(ToolParams, extra="ignore"):
    jail: str = Field(description="Jail name")
    note: str | None = Field(default=None, description="Optional note stored with the snapshot (e.g. 'before upgrade')")


class RestoreParams(ToolParams, extra="ignore"):
    jail: str = Field(description="Jail name")
    snapshot: str = Field(description="Snapshot name (or a unique prefix) to roll back to")


def _guard(fn) -> Any:
    try:
        return fn()
    except JailError as exc:
        return ToolError(str(exc))
    except Exception as exc:  # pragma: no cover - defensive
        return ToolError(f"jail-rewind failed: {type(exc).__name__}: {exc}")


def snapshots(services: Services, args: dict) -> Any:
    def run():
        rows = svc.snapshots(services, args.get("jail") or "")
        return {"count": len(rows), "snapshots": rows}

    return _guard(run)


def snapshot(services: Services, args: dict) -> Any:
    return _guard(lambda: svc.snapshot(services, args.get("jail") or "", args.get("note") or ""))


def restore(services: Services, args: dict) -> Any:
    return _guard(lambda: svc.restore(services, args.get("jail") or "", args.get("snapshot") or ""))
