"""Parameter models and tool handlers for the uk-brief plugin."""

from __future__ import annotations

import logging

from hermes_sdk import Services, ToolError, ToolParams
from pydantic import Field

from .store import StoreError, UkBriefStore

logger = logging.getLogger(__name__)


class StatusParams(ToolParams):
    probe: bool = Field(
        default=False,
        description=(
            "When true, make one light request per source (and a Companies House check when "
            "the API key is configured) and report reachability. Default false."
        ),
    )


class GovSearchParams(ToolParams):
    query: str = Field(
        min_length=1,
        max_length=200,
        description="Keywords to search on GOV.UK (guidance, publications, news, policies).",
    )
    limit: int = Field(
        default=5,
        ge=1,
        le=25,
        description="Maximum results returned (1-25, default 5).",
    )


class CompanyParams(ToolParams):
    query: str = Field(
        min_length=1,
        max_length=200,
        description="Company name or number to search on Companies House.",
    )
    limit: int = Field(
        default=5,
        ge=1,
        le=25,
        description="Maximum companies returned (1-25, default 5).",
    )


class FloodParams(ToolParams):
    lat: float | None = Field(
        default=None,
        ge=-90,
        le=90,
        description="Latitude in decimal degrees (England coverage); provide together with lon.",
    )
    lon: float | None = Field(
        default=None,
        ge=-180,
        le=180,
        description="Longitude in decimal degrees; sent to the EA API as `long`.",
    )
    radius_km: float | None = Field(
        default=None,
        ge=1,
        le=100,
        description="Search radius in km around lat/lon (1-100, default from settings: 20).",
    )
    min_severity: int | None = Field(
        default=None,
        ge=1,
        le=4,
        description=(
            "Optional minimum EA severity level (1 severe flood warning, 2 flood warning, "
            "3 flood alert, 4 no longer in force). Sent as the API parameter `min-severity`."
        ),
    )
    limit: int = Field(
        default=20,
        ge=1,
        le=50,
        description="Maximum flood areas returned, most severe first (1-50, default 20).",
    )


class CrimeParams(ToolParams):
    lat: float = Field(
        ge=-90,
        le=90,
        description="Latitude in decimal degrees (England, Wales and Northern Ireland).",
    )
    lng: float = Field(
        ge=-180,
        le=180,
        description="Longitude in decimal degrees.",
    )
    month: str | None = Field(
        default=None,
        max_length=7,
        description="Optional month YYYY-MM; omit for the API's latest available month.",
    )
    sample_limit: int | None = Field(
        default=None,
        ge=0,
        le=10,
        description="Maximum sample crime records included alongside the summary (0-10, default 3).",
    )


def _fail(exc: StoreError) -> ToolError:
    return ToolError(str(exc), {"reason": exc.reason})


def _internal(name: str, exc: BaseException) -> ToolError:
    logger.error("%s failed (%s)", name, type(exc).__name__)
    return ToolError(f"{name} failed ({type(exc).__name__}).", {"reason": "internal"})


def handle_status(services: Services, args: StatusParams) -> object:
    try:
        return UkBriefStore(services).status(probe=bool(args.probe))
    except StoreError as exc:
        return _fail(exc)
    except (Exception, SystemExit) as exc:  # noqa: BLE001 - tool boundary
        return _internal("uk_status", exc)


def handle_gov_search(services: Services, args: GovSearchParams) -> object:
    try:
        return UkBriefStore(services).gov_search(args.query, args.limit)
    except StoreError as exc:
        return _fail(exc)
    except (Exception, SystemExit) as exc:  # noqa: BLE001 - tool boundary
        return _internal("uk_gov_search", exc)


def handle_company(services: Services, args: CompanyParams) -> object:
    try:
        return UkBriefStore(services).company_search(args.query, args.limit)
    except StoreError as exc:
        return _fail(exc)
    except (Exception, SystemExit) as exc:  # noqa: BLE001 - tool boundary
        return _internal("uk_company", exc)


def handle_flood(services: Services, args: FloodParams) -> object:
    try:
        return UkBriefStore(services).flood(
            args.lat, args.lon, args.radius_km, args.min_severity, args.limit
        )
    except StoreError as exc:
        return _fail(exc)
    except (Exception, SystemExit) as exc:  # noqa: BLE001 - tool boundary
        return _internal("uk_flood", exc)


def handle_crime(services: Services, args: CrimeParams) -> object:
    try:
        return UkBriefStore(services).crime(args.lat, args.lng, args.month, args.sample_limit)
    except StoreError as exc:
        return _fail(exc)
    except (Exception, SystemExit) as exc:  # noqa: BLE001 - tool boundary
        return _internal("uk_crime", exc)
