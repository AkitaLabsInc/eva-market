"""Model-facing parameter models and tool handlers for the UniFi Network plugin.

The SDK declarations live in ``__init__.py``.  Handlers return JSON-serialisable dicts on
success and ``ToolError`` on expected failures; they never include the API key or raw
request URLs with credentials in messages.
"""

from __future__ import annotations

import logging
from typing import Any

from hermes_sdk import Services, ToolError, ToolParams
from pydantic import Field

from . import unifi_service as svc
from .unifi_service import UnifiError

logger = logging.getLogger(__name__)


class SiteParams(ToolParams):
    site: str | None = Field(
        default=None,
        description=(
            "Site name, internalReference (e.g. 'default'), or UUID. Omit it when the console "
            "has exactly one site; with several sites the error lists them."
        ),
    )


class ClientLookupParams(ToolParams):
    query: str = Field(
        min_length=1,
        description=(
            "Client name (case-insensitive substring), IP address, MAC address (any common "
            "case/separator), or client UUID."
        ),
    )
    site: str | None = Field(
        default=None,
        description=(
            "Limit the lookup to this site (name, internalReference, or UUID). Omit to search "
            "every site on the console."
        ),
    )


def _guard(fn) -> Any:
    try:
        return fn()
    except UnifiError as exc:
        details: dict[str, str | int | float | bool | None] = {"reason": exc.reason}
        if exc.status is not None:
            details["status"] = int(exc.status)
        return ToolError(str(exc), details)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        logger.error("unifi tool failed (%s)", type(exc).__name__)
        return ToolError(f"UniFi request failed ({type(exc).__name__}).")


def sites(services: Services) -> Any:
    return _guard(lambda: svc.sites(services))


def devices(services: Services, args: dict) -> Any:
    return _guard(lambda: svc.devices(services, site=args.get("site")))


def clients(services: Services, args: dict) -> Any:
    return _guard(lambda: svc.clients(services, site=args.get("site")))


def networks(services: Services, args: dict) -> Any:
    return _guard(lambda: svc.networks(services, site=args.get("site")))


def client_lookup(services: Services, args: dict) -> Any:
    return _guard(
        lambda: svc.client_lookup(
            services, str(args.get("query") or ""), site=args.get("site")
        )
    )
