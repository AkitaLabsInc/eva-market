"""Model-facing parameter models and tool handlers for the plow-tracker plugin.

The SDK declarations live in ``__init__.py``. Handlers turn profile services into JSON
values or ``ToolError`` and never include raw URLs or unredacted upstream bodies in
messages.
"""

from __future__ import annotations

import logging
from typing import Any

from hermes_sdk import Services, ToolError, ToolParams
from pydantic import Field

from .service import DEFAULT_LIMIT, MAX_LIMIT, PlowError, PlowService

logger = logging.getLogger(__name__)


class StatusParams(ToolParams):
    refresh: bool = Field(
        default=False,
        description=(
            "When true, bypass the two-minute snapshot cache and refresh from the Town's "
            "portal now."
        ),
    )


class RoadsParams(ToolParams):
    street: str | None = Field(
        default=None,
        description=(
            "Optional street-name filter, matched case-, accent- and punctuation-"
            "insensitively as a substring (e.g. 'King', 'queen st', 'kings'). Merged "
            "name variants such as KING STREET / King Street match the same street."
        ),
    )
    status: str | None = Field(
        default=None,
        description=(
            "Optional service-status filter: a derived state category ('serviced', "
            "'no_recent_service', 'not_maintained', 'unknown') or a substring of the "
            "published state label (e.g. 'Not Town', '8 Hrs'). A street matches when any "
            "of its service entries matches."
        ),
    )
    layer: str | None = Field(
        default=None,
        description=(
            "Optional layer-name filter as a substring (e.g. 'Streets' or 'Sidewalks'). "
            "A street matches when any of its service entries is in a matching layer."
        ),
    )
    limit: int = Field(
        default=DEFAULT_LIMIT,
        ge=1,
        le=MAX_LIMIT,
        description=(
            f"Maximum number of streets to return after filtering and ranking "
            f"(1-{MAX_LIMIT}, default {DEFAULT_LIMIT})."
        ),
    )
    refresh: bool = Field(
        default=False,
        description=(
            "When true, bypass the two-minute snapshot cache and refresh from the Town's "
            "portal now."
        ),
    )


class SummaryParams(ToolParams):
    refresh: bool = Field(
        default=False,
        description=(
            "When true, bypass the two-minute snapshot cache and refresh from the Town's "
            "portal now."
        ),
    )


def _service(services: Services) -> PlowService:
    return PlowService(services)


def _error(services: Services, exc: BaseException) -> str:
    text = str(exc) or type(exc).__name__
    redaction = getattr(services, "redaction", None)
    if redaction is not None:
        try:
            return redaction.redact(text)
        except Exception:
            return text
    return text


def _unexpected(what: str, exc: BaseException) -> ToolError:
    logger.error("plow tracker %s failed (%s)", what, type(exc).__name__)
    return ToolError(f"Plow tracker {what} request failed ({type(exc).__name__}).")


def handle_status(services: Services, args: StatusParams) -> Any:
    try:
        return _service(services).status(refresh=args.refresh)
    except PlowError as exc:
        return ToolError(_error(services, exc), {"reason": exc.reason})
    except (Exception, SystemExit) as exc:  # noqa: BLE001 - tool boundary
        return _unexpected("status", exc)


def handle_roads(services: Services, args: RoadsParams) -> Any:
    try:
        return _service(services).roads(
            street=args.street,
            status=args.status,
            layer=args.layer,
            limit=args.limit,
            refresh=args.refresh,
        )
    except PlowError as exc:
        return ToolError(_error(services, exc), {"reason": exc.reason})
    except (Exception, SystemExit) as exc:  # noqa: BLE001 - tool boundary
        return _unexpected("roads", exc)


def handle_summary(services: Services, args: SummaryParams) -> Any:
    try:
        return _service(services).summary(refresh=args.refresh)
    except PlowError as exc:
        return ToolError(_error(services, exc), {"reason": exc.reason})
    except (Exception, SystemExit) as exc:  # noqa: BLE001 - tool boundary
        return _unexpected("summary", exc)
