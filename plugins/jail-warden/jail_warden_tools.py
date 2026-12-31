"""Agent-facing tools for Jail Warden (FreeBSD jail fleet)."""

from __future__ import annotations

from typing import Any

from hermes_sdk import Services, ToolError, ToolParams
from pydantic import Field

from . import jail_warden_service as svc
from .jail_core import JailError


class JailNameParams(ToolParams, extra="ignore"):
    jail: str = Field(description="Jail name (or jid)")


class JailExecParams(ToolParams, extra="ignore"):
    jail: str = Field(description="Jail name (or jid)")
    command: str = Field(description="Shell command to run inside the jail with /bin/sh -c")
    timeout: int | None = Field(default=None, description="Seconds before aborting the command (default 60)")


def _guard(fn) -> Any:
    try:
        return fn()
    except JailError as exc:
        return ToolError(str(exc))
    except Exception as exc:  # pragma: no cover - defensive
        return ToolError(f"jail-warden failed: {type(exc).__name__}: {exc}")


def list_jails(services: Services) -> Any:
    return _guard(lambda: {"count": len(svc.list_all(services)), "jails": svc.list_all(services)})


def jail_status(services: Services, args: dict) -> Any:
    return _guard(lambda: svc.status(services, args.get("jail") or ""))


def jail_start(services: Services, args: dict) -> Any:
    return _guard(lambda: svc.start(services, args.get("jail") or ""))


def jail_stop(services: Services, args: dict) -> Any:
    return _guard(lambda: svc.stop(services, args.get("jail") or ""))


def jail_restart(services: Services, args: dict) -> Any:
    return _guard(lambda: svc.restart(services, args.get("jail") or ""))


def jail_exec(services: Services, args: dict) -> Any:
    return _guard(
        lambda: svc.exec_in(
            services,
            args.get("jail") or "",
            args.get("command") or "",
            timeout=float(args.get("timeout") or 60),
        )
    )
