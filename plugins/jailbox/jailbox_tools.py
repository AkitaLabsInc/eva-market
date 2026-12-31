"""Agent-facing tools for Jailbox (FreeBSD jail sandboxes)."""

from __future__ import annotations

from typing import Any

from hermes_sdk import Services, ToolError, ToolParams
from pydantic import Field

from . import jailbox_service as svc
from .jail_core import JailError


class RunParams(ToolParams, extra="ignore"):
    command: str = Field(description="Shell command to run inside the sandbox jail (passed to /bin/sh -c)")
    template: str | None = Field(default=None, description="Template name (default: the plugin's template setting, usually 'base')")
    network: bool | None = Field(default=None, description="True shares the host network stack; False (default) creates a VNET jail with no interfaces — no connectivity")
    timeout: int | None = Field(default=None, description="Seconds before the command is aborted (default: the plugin's timeout setting)")
    mounts: list[str] | None = Field(default=None, description="Host paths to nullfs-mount inside the jail: 'PATH' (read-only), 'PATH:ro' or 'PATH:rw'; each appears at /mnt/<basename>")
    keep: bool = Field(default=False, description="Keep the jail and its ZFS clone for inspection instead of destroying them")


def _guard(fn) -> Any:
    try:
        return fn()
    except JailError as exc:
        return ToolError(str(exc))
    except Exception as exc:  # pragma: no cover - defensive
        return ToolError(f"jailbox failed: {type(exc).__name__}: {exc}")


def run(services: Services, args: dict) -> Any:
    return _guard(
        lambda: svc.run_sandbox(
            services,
            args.get("command") or "",
            template=args.get("template"),
            network=args.get("network"),
            timeout=args.get("timeout"),
            mounts=args.get("mounts"),
            keep=bool(args.get("keep")),
        )
    )


def templates(services: Services) -> Any:
    return _guard(lambda: {"templates": svc.list_templates(services)})


def status(services: Services) -> Any:
    return _guard(lambda: svc.status(services))


def gc(services: Services) -> Any:
    return _guard(lambda: svc.gc(services))
