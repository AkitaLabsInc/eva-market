"""Agent-facing tools for the Tor plugin."""

from __future__ import annotations

from typing import Any

from hermes_sdk import Services, ToolError, ToolParams
from pydantic import Field

from . import tor_service as svc
from .tor_service import TorError


class ApplyParams(ToolParams, extra="ignore"):
    restart: bool = Field(default=False, description="Restart tor after installing the fragment (default false)")


class BootstrapParams(ToolParams, extra="ignore"):
    timeout: int | None = Field(default=None, description="Seconds to wait for bootstrap to reach 100% (default 120)")


def _guard(fn) -> Any:
    try:
        return fn()
    except TorError as exc:
        return ToolError(str(exc))
    except Exception as exc:  # pragma: no cover - defensive
        return ToolError(f"tor failed: {type(exc).__name__}: {exc}")


def status(services: Services) -> Any:
    return _guard(lambda: svc.status(services))


def start(services: Services) -> Any:
    return _guard(lambda: svc.start(services))


def stop(services: Services) -> Any:
    return _guard(lambda: svc.stop(services))


def apply_config(services: Services, args: dict) -> Any:
    return _guard(lambda: svc.apply_config(services, restart=bool(args.get("restart"))))


def bootstrap(services: Services, args: dict) -> Any:
    timeout = args.get("timeout")
    return _guard(lambda: svc.wait_bootstrap(services, timeout=float(timeout) if timeout is not None else 120.0))
