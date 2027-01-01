"""Agent-facing tools for the Mullvad plugin."""

from __future__ import annotations

from typing import Any

from hermes_sdk import Services, ToolError, ToolParams
from pydantic import Field

from . import mullvad_service as svc
from .mullvad_service import MullvadError


class SetupParams(ToolParams, extra="ignore"):
    country: str | None = Field(default=None, description="Two-letter country code, e.g. ca (overrides settings)")
    city: str | None = Field(default=None, description="City code within the country, e.g. yto (overrides settings)")
    hostname: str | None = Field(default=None, description="Exact relay hostname, e.g. ca-tor-wg-101 (overrides settings)")


class ServersParams(ToolParams, extra="ignore"):
    refresh: bool = Field(default=False, description="Refetch the relay list instead of using the cached copy")


def _guard(fn) -> Any:
    try:
        return fn()
    except MullvadError as exc:
        return ToolError(str(exc))
    except Exception as exc:  # pragma: no cover - defensive
        return ToolError(f"mullvad failed: {type(exc).__name__}: {exc}")


def status(services: Services) -> Any:
    return _guard(lambda: svc.status(services))


def servers(services: Services, args: dict) -> Any:
    return _guard(lambda: {"servers": svc.servers(services, refresh=bool(args.get("refresh")))})


def setup(services: Services, args: dict) -> Any:
    return _guard(
        lambda: svc.setup(
            services,
            country=args.get("country"),
            city=args.get("city"),
            hostname=args.get("hostname"),
        )
    )


def up(services: Services) -> Any:
    return _guard(lambda: svc.up(services))


def down(services: Services) -> Any:
    return _guard(lambda: svc.down(services))
