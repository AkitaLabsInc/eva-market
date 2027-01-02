"""Parameter models and handlers for the canada-transit-desk plugin."""
from __future__ import annotations

from hermes_sdk import Services, ToolError, ToolParams
from pydantic import Field

from .service import (
    AGENCIES,
    DEFAULT_NEXT_LIMIT,
    DEFAULT_NEAR_LIMIT,
    DEFAULT_REALTIME_LIMIT,
    DEFAULT_ROUTE_LIMIT,
    MAX_NEXT_LIMIT,
    MAX_NEAR_LIMIT,
    MAX_REALTIME_LIMIT,
    MAX_ROUTE_LIMIT,
    CanadaTransitError,
    CanadaTransitService,
)

_AGENCY_LIST = ", ".join(sorted(AGENCIES))
AGENCY_DESC = f"Agency key (one of: {_AGENCY_LIST}; a few city aliases are accepted)."


class StatusParams(ToolParams):
    agency: str | None = Field(default=None, max_length=100, description=f"Optional single {AGENCY_DESC} Without it, all agencies are listed.")
    probe: bool = Field(default=True, description="Probe live sources. Single-agency probes also load the static GTFS feed (download if cold); all-agency probes check realtime health + cache state only (no static downloads). False makes no network calls.")


class RoutesParams(ToolParams):
    agency: str = Field(..., min_length=1, max_length=100, description=AGENCY_DESC)
    query: str | None = Field(default=None, max_length=200, description="Optional free-text match over route_id, short name and long name (all words must match).")
    limit: int = Field(default=DEFAULT_ROUTE_LIMIT, ge=1, le=MAX_ROUTE_LIMIT, description=f"Maximum routes to return (1-{MAX_ROUTE_LIMIT}, default {DEFAULT_ROUTE_LIMIT}).")
    offset: int = Field(default=0, ge=0, description="Routes to skip for paging (default 0).")
    refresh: bool = Field(default=False, description="Bypass the cached static GTFS feed and re-download it.")


class StopsNearParams(ToolParams):
    agency: str = Field(..., min_length=1, max_length=100, description=AGENCY_DESC)
    lat: float = Field(..., ge=-90, le=90, description="Latitude in decimal degrees.")
    lon: float = Field(..., ge=-180, le=180, description="Longitude in decimal degrees.")
    radius_km: float = Field(default=2.0, gt=0, le=50, description="Search radius in kilometres (default 2.0, max 50). Straight-line haversine distance.")
    limit: int = Field(default=DEFAULT_NEAR_LIMIT, ge=1, le=MAX_NEAR_LIMIT, description=f"Maximum stops to return (1-{MAX_NEAR_LIMIT}, default {DEFAULT_NEAR_LIMIT}).")
    refresh: bool = Field(default=False, description="Bypass the cached static GTFS feed and re-download it.")


class NextParams(ToolParams):
    agency: str = Field(..., min_length=1, max_length=100, description=AGENCY_DESC)
    stop: str = Field(..., min_length=1, max_length=300, description="GTFS stop_id, stop_code, or stop name (exact id/code preferred; name substring search otherwise).")
    limit: int = Field(default=DEFAULT_NEXT_LIMIT, ge=1, le=MAX_NEXT_LIMIT, description=f"Maximum departures to return (1-{MAX_NEXT_LIMIT}, default {DEFAULT_NEXT_LIMIT}).")
    date: str | None = Field(default=None, max_length=16, description="Service date YYYY-MM-DD in the agency feed timezone (default today).")
    refresh: bool = Field(default=False, description="Bypass the cached static GTFS feed and re-download it.")


class RouteDetailParams(ToolParams):
    agency: str = Field(..., min_length=1, max_length=100, description=AGENCY_DESC)
    route: str = Field(..., min_length=1, max_length=200, description="GTFS route_id, route_short_name, or route_long_name.")
    date: str | None = Field(default=None, max_length=16, description="Service date YYYY-MM-DD in the agency feed timezone used to pick a representative active trip (default today).")
    refresh: bool = Field(default=False, description="Bypass the cached static GTFS feed and re-download it.")


class RealtimeParams(ToolParams):
    agency: str = Field(..., min_length=1, max_length=100, description=AGENCY_DESC)
    lat: float | None = Field(default=None, ge=-90, le=90, description="Optional latitude for a proximity filter; must be given with lon.")
    lon: float | None = Field(default=None, ge=-180, le=180, description="Optional longitude for a proximity filter; must be given with lat.")
    radius_km: float | None = Field(default=None, gt=0, le=50, description="Proximity radius in km when lat/lon are given (default 2.0).")
    route: str | None = Field(default=None, max_length=100, description="Optional route_id filter.")
    limit: int = Field(default=DEFAULT_REALTIME_LIMIT, ge=1, le=MAX_REALTIME_LIMIT, description=f"Maximum vehicles to return (1-{MAX_REALTIME_LIMIT}, default {DEFAULT_REALTIME_LIMIT}).")


def _error(exc: CanadaTransitError) -> ToolError:
    details: dict[str, object] = {"reason": exc.reason}
    if exc.status is not None:
        details["status"] = exc.status
    return ToolError(str(exc), details)


def _guard(fn):
    try:
        return fn()
    except CanadaTransitError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return ToolError(f"Canada Transit request failed ({type(exc).__name__}).", {"reason": "error"})


def transit_status(services: Services, args: StatusParams) -> object:
    return _guard(lambda: CanadaTransitService(services).status(args.agency, probe=args.probe))


def transit_routes(services: Services, args: RoutesParams) -> object:
    return _guard(lambda: CanadaTransitService(services).transit_routes(args.agency, args.query, limit=args.limit, offset=args.offset, refresh=args.refresh))


def transit_stops_near(services: Services, args: StopsNearParams) -> object:
    return _guard(lambda: CanadaTransitService(services).transit_stops_near(args.agency, args.lat, args.lon, radius_km=args.radius_km, limit=args.limit, refresh=args.refresh))


def transit_next(services: Services, args: NextParams) -> object:
    return _guard(lambda: CanadaTransitService(services).transit_next(args.agency, args.stop, limit=args.limit, date_value=args.date, refresh=args.refresh))


def transit_route_detail(services: Services, args: RouteDetailParams) -> object:
    return _guard(lambda: CanadaTransitService(services).transit_route_detail(args.agency, args.route, date_value=args.date, refresh=args.refresh))


def transit_realtime(services: Services, args: RealtimeParams) -> object:
    return _guard(lambda: CanadaTransitService(services).transit_realtime(args.agency, args.lat, args.lon, radius_km=args.radius_km, route=args.route, limit=args.limit))
