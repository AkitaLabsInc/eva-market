"""Parameter models and handlers for the niagara-region-desk plugin."""
from __future__ import annotations

from hermes_sdk import Services, ToolError, ToolParams
from pydantic import Field

from .service import (
    DEFAULT_NEWS_LIMIT,
    DEFAULT_NEXT_LIMIT,
    DEFAULT_NEAR_LIMIT,
    DEFAULT_OPENDATA_LIMIT,
    DEFAULT_REALTIME_LIMIT,
    DEFAULT_ROUTE_LIMIT,
    MAX_NEWS_LIMIT,
    MAX_NEXT_LIMIT,
    MAX_NEAR_LIMIT,
    MAX_OPENDATA_LIMIT,
    MAX_REALTIME_LIMIT,
    MAX_ROUTE_LIMIT,
    NiagaraError,
    NiagaraService,
)


class StatusParams(ToolParams):
    probe: bool = Field(default=True, description="Probe every live source (static GTFS cache/download, GTFS-RT health, CKAN, news, waste finder). False returns cache state and verification notes only, no network.")


class RoutesParams(ToolParams):
    query: str | None = Field(default=None, max_length=200, description="Optional free-text match over route_id, short name and long name (all words must match).")
    limit: int = Field(default=DEFAULT_ROUTE_LIMIT, ge=1, le=MAX_ROUTE_LIMIT, description=f"Maximum routes to return (1-{MAX_ROUTE_LIMIT}, default {DEFAULT_ROUTE_LIMIT}).")
    offset: int = Field(default=0, ge=0, description="Routes to skip for paging (default 0).")
    refresh: bool = Field(default=False, description="Bypass the cached static GTFS feed and re-download it.")


class StopsNearParams(ToolParams):
    lat: float = Field(..., ge=-90, le=90, description="Latitude in decimal degrees.")
    lon: float = Field(..., ge=-180, le=180, description="Longitude in decimal degrees.")
    radius_km: float = Field(default=2.0, gt=0, le=50, description="Search radius in kilometres (default 2.0, max 50). Straight-line haversine distance.")
    limit: int = Field(default=DEFAULT_NEAR_LIMIT, ge=1, le=MAX_NEAR_LIMIT, description=f"Maximum stops to return (1-{MAX_NEAR_LIMIT}, default {DEFAULT_NEAR_LIMIT}).")
    refresh: bool = Field(default=False, description="Bypass the cached static GTFS feed and re-download it.")


class NextParams(ToolParams):
    stop: str = Field(..., min_length=1, max_length=300, description="GTFS stop_id, stop_code, or stop name (exact id/code preferred; name substring search otherwise).")
    limit: int = Field(default=DEFAULT_NEXT_LIMIT, ge=1, le=MAX_NEXT_LIMIT, description=f"Maximum departures to return (1-{MAX_NEXT_LIMIT}, default {DEFAULT_NEXT_LIMIT}).")
    date: str | None = Field(default=None, max_length=16, description="Service date YYYY-MM-DD in America/Toronto (default today).")
    refresh: bool = Field(default=False, description="Bypass the cached static GTFS feed and re-download it.")


class RouteDetailParams(ToolParams):
    route: str = Field(..., min_length=1, max_length=200, description="GTFS route_id, route_short_name, or route_long_name.")
    date: str | None = Field(default=None, max_length=16, description="Service date YYYY-MM-DD in America/Toronto used to pick a representative active trip (default today).")
    refresh: bool = Field(default=False, description="Bypass the cached static GTFS feed and re-download it.")


class RealtimeParams(ToolParams):
    lat: float | None = Field(default=None, ge=-90, le=90, description="Optional latitude for a proximity filter; must be given with lon.")
    lon: float | None = Field(default=None, ge=-180, le=180, description="Optional longitude for a proximity filter; must be given with lat.")
    radius_km: float | None = Field(default=None, gt=0, le=50, description="Proximity radius in km when lat/lon are given (default 2.0).")
    route: str | None = Field(default=None, max_length=100, description="Optional route_id filter (e.g. '408').")
    limit: int = Field(default=DEFAULT_REALTIME_LIMIT, ge=1, le=MAX_REALTIME_LIMIT, description=f"Maximum vehicles to return (1-{MAX_REALTIME_LIMIT}, default {DEFAULT_REALTIME_LIMIT}).")


class WasteParams(ToolParams):
    address: str | None = Field(default=None, max_length=300, description="Free-text address. If it names a Niagara municipality, the guide Week A/B cycle for that municipality is returned. No per-address day is claimed (guide-based).")
    municipality: str | None = Field(default=None, max_length=100, description="Niagara municipality name (e.g. 'St. Catharines', 'Niagara Falls'). Takes precedence over address text.")


class OpendataParams(ToolParams):
    query: str | None = Field(default=None, max_length=300, description="Optional CKAN free-text query (q parameter).")
    org: str | None = Field(default=None, max_length=100, description="Optional CKAN organization slug filter, e.g. 'niagara-region' (sent as fq=organization:<org>).")
    limit: int = Field(default=DEFAULT_OPENDATA_LIMIT, ge=1, le=MAX_OPENDATA_LIMIT, description=f"CKAN rows to return (1-{MAX_OPENDATA_LIMIT}, default {DEFAULT_OPENDATA_LIMIT}).")
    offset: int = Field(default=0, ge=0, description="CKAN start offset for paging (default 0).")


class NewsParams(ToolParams):
    limit: int = Field(default=DEFAULT_NEWS_LIMIT, ge=1, le=MAX_NEWS_LIMIT, description=f"Maximum posts to return (1-{MAX_NEWS_LIMIT}, default {DEFAULT_NEWS_LIMIT}).")


def _error(exc: NiagaraError) -> ToolError:
    details: dict[str, object] = {"reason": exc.reason}
    if exc.status is not None:
        details["status"] = exc.status
    return ToolError(str(exc), details)


def _guard(fn):
    try:
        return fn()
    except NiagaraError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return ToolError(f"Niagara Region request failed ({type(exc).__name__}).", {"reason": "error"})


def region_status(services: Services, args: StatusParams) -> object:
    return _guard(lambda: NiagaraService(services).status(probe=args.probe))


def transit_routes(services: Services, args: RoutesParams) -> object:
    return _guard(lambda: NiagaraService(services).transit_routes(args.query, limit=args.limit, offset=args.offset, refresh=args.refresh))


def transit_stops_near(services: Services, args: StopsNearParams) -> object:
    return _guard(lambda: NiagaraService(services).transit_stops_near(args.lat, args.lon, radius_km=args.radius_km, limit=args.limit, refresh=args.refresh))


def transit_next(services: Services, args: NextParams) -> object:
    return _guard(lambda: NiagaraService(services).transit_next(args.stop, limit=args.limit, date_value=args.date, refresh=args.refresh))


def transit_route_detail(services: Services, args: RouteDetailParams) -> object:
    return _guard(lambda: NiagaraService(services).transit_route_detail(args.route, date_value=args.date, refresh=args.refresh))


def transit_realtime(services: Services, args: RealtimeParams) -> object:
    return _guard(lambda: NiagaraService(services).transit_realtime(args.lat, args.lon, radius_km=args.radius_km, route=args.route, limit=args.limit))


def waste_lookup(services: Services, args: WasteParams) -> object:
    return _guard(lambda: NiagaraService(services).waste_lookup(args.address, args.municipality))


def opendata_search(services: Services, args: OpendataParams) -> object:
    return _guard(lambda: NiagaraService(services).opendata_search(args.query, org=args.org, limit=args.limit, offset=args.offset))


def region_news(services: Services, args: NewsParams) -> object:
    return _guard(lambda: NiagaraService(services).region_news(args.limit))
