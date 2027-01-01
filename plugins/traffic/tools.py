"""Model-facing parameter models and tool handlers for the traffic plugin.

The SDK declarations live in ``__init__.py``. Handlers turn profile services into JSON
values or ``ToolError`` and never include the API key or unredacted upstream bodies in
messages.
"""

from __future__ import annotations

import logging
from typing import Any, Literal

from hermes_sdk import Services, ToolError, ToolParams
from pydantic import Field

from .service import (
    DEFAULT_LIMIT,
    MAX_LIMIT,
    TrafficService,
    TrafficServiceError,
)
from .transport import FetchError

logger = logging.getLogger(__name__)


class TrafficEventsParams(ToolParams):
    highway: str | None = Field(
        default=None,
        description=(
            "Optional roadway filter, e.g. '401', 'Highway 401', 'QEW', 'HWY 404'. "
            "Every word must match a roadway word; the Highway/Hwy prefix is ignored on "
            "both sides, and numeric fragments match exactly ('17' does not match '17A')."
        ),
    )
    region: str | None = Field(
        default=None,
        description=(
            "Optional Ontario 511 region: Central, Eastern, Northeastern, Northwestern "
            "or Southwestern."
        ),
    )
    kind: Literal["all", "incidents", "closures"] = Field(
        default="all",
        description=(
            "Event category to include: 'all' (default), 'incidents' (collisions, "
            "disabled vehicles, other incidents) or 'closures' (incident closures)."
        ),
    )
    query: str | None = Field(
        default=None,
        description=(
            "Free-text match across description, roadway, location, type, source, region "
            "and comment. Results are ranked by match strength when query is set."
        ),
    )
    limit: int = Field(
        default=DEFAULT_LIMIT,
        ge=1,
        le=MAX_LIMIT,
        description=f"Maximum events to return (1-{MAX_LIMIT}, default {DEFAULT_LIMIT}).",
    )
    offset: int = Field(
        default=0,
        ge=0,
        description="Number of matching events to skip for paging (default 0).",
    )
    refresh: bool = Field(
        default=False,
        description="Bypass the cached incident feed and re-fetch it from Ontario 511.",
    )


class TrafficConstructionParams(ToolParams):
    kind: Literal["roadwork", "projects", "all"] = Field(
        default="roadwork",
        description=(
            "Which construction feed to include: 'roadwork' (default; current and future "
            "roadwork notices from the Roadwork layer), 'projects' (longer-term "
            "ConstructionProjects entries) or 'all' (both)."
        ),
    )
    highway: str | None = Field(
        default=None,
        description=(
            "Optional roadway filter, e.g. '401', 'Highway 401', 'QEW'. The Highway/Hwy "
            "prefix is ignored on both sides; numeric fragments match exactly."
        ),
    )
    region: str | None = Field(
        default=None,
        description=(
            "Optional Ontario 511 region: Central, Eastern, Northeastern, Northwestern "
            "or Southwestern."
        ),
    )
    query: str | None = Field(
        default=None,
        description=(
            "Free-text match across description, roadway, location, type, lanes, contract "
            "id, city, source and region. Results are ranked when query is set."
        ),
    )
    limit: int = Field(
        default=DEFAULT_LIMIT,
        ge=1,
        le=MAX_LIMIT,
        description=f"Maximum records to return (1-{MAX_LIMIT}, default {DEFAULT_LIMIT}).",
    )
    offset: int = Field(
        default=0,
        ge=0,
        description="Number of matching records to skip for paging (default 0).",
    )
    refresh: bool = Field(
        default=False,
        description="Bypass the cached construction feed and re-fetch it from Ontario 511.",
    )


class TrafficConditionsParams(ToolParams):
    highway: str | None = Field(
        default=None,
        description=(
            "Highway filter, e.g. '401', 'Highway 17', '599'. The Highway/Hwy prefix is "
            "ignored on both sides; numeric fragments match exactly ('17' never matches '17A')."
        ),
    )
    region: str | None = Field(
        default=None,
        description=(
            "Optional Ontario 511 region: Central, Eastern, Northeastern, Northwestern "
            "or Southwestern. For the public feed this is derived from the MTO patrol-area "
            "code in 'area' (NWR, NER, ER, CR, WR)."
        ),
    )
    condition: str | None = Field(
        default=None,
        description=(
            "Words that must appear in the reported condition text (primary plus "
            "secondary conditions), e.g. 'snow packed' or 'bare and wet'."
        ),
    )
    query: str | None = Field(
        default=None,
        description=(
            "Free-text match across description, roadway, area, condition, visibility, "
            "drifting and region. Results are ranked by match strength when query is set."
        ),
    )
    limit: int = Field(
        default=DEFAULT_LIMIT,
        ge=1,
        le=MAX_LIMIT,
        description=f"Maximum road-condition rows to return (1-{MAX_LIMIT}, default {DEFAULT_LIMIT}).",
    )
    offset: int = Field(
        default=0,
        ge=0,
        description="Number of matching rows to skip for paging (default 0).",
    )
    refresh: bool = Field(
        default=False,
        description="Bypass the cached road-conditions feed and re-fetch it from Ontario 511.",
    )


class TrafficAlertsParams(ToolParams):
    region: str | None = Field(
        default=None,
        description=(
            "Optional Ontario 511 region: Central, Eastern, Northeastern, Northwestern "
            "or Southwestern. Alerts with no listed regions are province-wide and match "
            "every region filter."
        ),
    )
    high_importance_only: bool = Field(
        default=False,
        description="When true, return only alerts Ontario 511 flags as high importance.",
    )
    query: str | None = Field(
        default=None,
        description="Free-text match across alert message, notes and regions.",
    )
    limit: int = Field(
        default=DEFAULT_LIMIT,
        ge=1,
        le=MAX_LIMIT,
        description=f"Maximum alerts to return (1-{MAX_LIMIT}, default {DEFAULT_LIMIT}).",
    )
    offset: int = Field(
        default=0,
        ge=0,
        description="Number of matching alerts to skip for paging (default 0).",
    )
    refresh: bool = Field(
        default=False,
        description="Bypass the cached alerts feed and re-fetch it from Ontario 511.",
    )


def _error(services: Services, exc: BaseException) -> str:
    text = str(exc) or type(exc).__name__
    redaction = getattr(services, "redaction", None)
    if redaction is not None:
        try:
            return str(redaction.redact(text))
        except Exception:
            return text
    return text


def _fetch_reason(exc: FetchError) -> str:
    return {
        "rate_limit": "rate_limit",
        "not_found": "not_found",
        "refused": "refused",
        "parse": "bad_upstream_response",
        "too_large": "too_large",
    }.get(exc.kind, "upstream")


def _fetch_details(exc: FetchError) -> dict[str, Any]:
    details: dict[str, Any] = {"reason": _fetch_reason(exc)}
    if isinstance(exc.status, int):
        details["status"] = int(exc.status)
    return details


def handle_events(services: Services, args: TrafficEventsParams) -> object:
    try:
        return TrafficService(services).events(
            highway=args.highway,
            region=args.region,
            kind=args.kind,
            query=args.query,
            limit=args.limit,
            offset=args.offset,
            refresh=args.refresh,
        )
    except ValueError as exc:
        return ToolError(_error(services, exc), {"reason": "invalid_arguments"})
    except TrafficServiceError as exc:
        return ToolError(_error(services, exc), {"reason": exc.reason})
    except FetchError as exc:
        return ToolError(_error(services, exc), _fetch_details(exc))
    except (Exception, SystemExit) as exc:  # noqa: BLE001 - tool boundary
        logger.error("traffic_events failed (%s)", type(exc).__name__)
        return ToolError(f"Ontario 511 traffic event lookup failed ({type(exc).__name__}).")


def handle_construction(services: Services, args: TrafficConstructionParams) -> object:
    try:
        return TrafficService(services).construction(
            kind=args.kind,
            highway=args.highway,
            region=args.region,
            query=args.query,
            limit=args.limit,
            offset=args.offset,
            refresh=args.refresh,
        )
    except ValueError as exc:
        return ToolError(_error(services, exc), {"reason": "invalid_arguments"})
    except TrafficServiceError as exc:
        return ToolError(_error(services, exc), {"reason": exc.reason})
    except FetchError as exc:
        return ToolError(_error(services, exc), _fetch_details(exc))
    except (Exception, SystemExit) as exc:  # noqa: BLE001 - tool boundary
        logger.error("traffic_construction failed (%s)", type(exc).__name__)
        return ToolError(f"Ontario 511 construction lookup failed ({type(exc).__name__}).")


def handle_conditions(services: Services, args: TrafficConditionsParams) -> object:
    try:
        return TrafficService(services).conditions(
            highway=args.highway,
            region=args.region,
            condition=args.condition,
            query=args.query,
            limit=args.limit,
            offset=args.offset,
            refresh=args.refresh,
        )
    except ValueError as exc:
        return ToolError(_error(services, exc), {"reason": "invalid_arguments"})
    except TrafficServiceError as exc:
        return ToolError(_error(services, exc), {"reason": exc.reason})
    except FetchError as exc:
        return ToolError(_error(services, exc), _fetch_details(exc))
    except (Exception, SystemExit) as exc:  # noqa: BLE001 - tool boundary
        logger.error("traffic_conditions failed (%s)", type(exc).__name__)
        return ToolError(f"Ontario 511 road-condition lookup failed ({type(exc).__name__}).")


def handle_alerts(services: Services, args: TrafficAlertsParams) -> object:
    try:
        return TrafficService(services).alerts(
            region=args.region,
            high_importance_only=args.high_importance_only,
            query=args.query,
            limit=args.limit,
            offset=args.offset,
            refresh=args.refresh,
        )
    except ValueError as exc:
        return ToolError(_error(services, exc), {"reason": "invalid_arguments"})
    except TrafficServiceError as exc:
        return ToolError(_error(services, exc), {"reason": exc.reason})
    except FetchError as exc:
        return ToolError(_error(services, exc), _fetch_details(exc))
    except (Exception, SystemExit) as exc:  # noqa: BLE001 - tool boundary
        logger.error("traffic_alerts failed (%s)", type(exc).__name__)
        return ToolError(f"Ontario 511 alert lookup failed ({type(exc).__name__}).")
