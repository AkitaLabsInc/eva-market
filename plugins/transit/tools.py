"""Model-facing parameter models and tool handlers for the transit plugin.

The SDK declarations live in ``__init__.py``. Handlers turn profile services into JSON
values or ``ToolError`` and never include API keys or unredacted upstream bodies in
messages.
"""

from __future__ import annotations

import logging
from typing import Any, Literal

from hermes_sdk import Services, ToolError, ToolParams
from pydantic import Field

from .service import (
    DEFAULT_ALERT_LIMIT,
    DEFAULT_AGENCY_LIMIT,
    DEFAULT_DEPARTURE_LIMIT,
    DEFAULT_FEED_LIMIT,
    DEFAULT_NEARBY_LIMIT,
    DEFAULT_NEXT_SECONDS,
    DEFAULT_RADIUS_M,
    DEFAULT_TTC_LIMIT,
    MAX_AGENCY_LIMIT,
    MAX_ALERT_LIMIT,
    MAX_DEPARTURE_LIMIT,
    MAX_FEED_LIMIT,
    MAX_NEARBY_LIMIT,
    MAX_NEXT_SECONDS,
    MAX_RADIUS_M,
    MAX_TTC_LIMIT,
    MAX_RADIUS_KM,
    MIN_NEXT_SECONDS,
    MIN_RADIUS_M,
    MIN_RADIUS_KM,
    TransitService,
    TransitServiceError,
)
from .transport import FetchError

logger = logging.getLogger(__name__)

RelativeDate = Literal[
    "TODAY",
    "YESTERDAY",
    "TOMORROW",
    "MONDAY",
    "TUESDAY",
    "WEDNESDAY",
    "THURSDAY",
    "FRIDAY",
    "SATURDAY",
    "SUNDAY",
    "NEXT_MONDAY",
    "NEXT_TUESDAY",
    "NEXT_WEDNESDAY",
    "NEXT_THURSDAY",
    "NEXT_FRIDAY",
    "NEXT_SATURDAY",
    "NEXT_SUNDAY",
]


class TransitFeedsParams(ToolParams):
    query: str | None = Field(
        default=None,
        description=(
            "Free-text match over provider names and locations, e.g. 'TTC', 'Toronto', "
            "'TransLink', 'SNCF'. Acronyms match initials of provider words (TTC -> "
            "Toronto Transit Commission)."
        ),
    )
    country: str | None = Field(
        default=None,
        description="Two-letter ISO 3166-1 alpha-2 country code, e.g. 'CA', 'US', 'GB', 'FR'.",
    )
    data_type: Literal["all", "gtfs", "gtfs_rt"] = Field(
        default="all",
        description="'all', 'gtfs' (schedule/static feeds) or 'gtfs_rt' (realtime feeds).",
    )
    entity_type: Literal["vp", "tu", "sa"] | None = Field(
        default=None,
        description=(
            "Realtime entity filter: 'vp' (vehicle positions), 'tu' (trip updates) or "
            "'sa' (service alerts). Only realtime feeds carry these."
        ),
    )
    mdb_id: int | None = Field(
        default=None,
        ge=1,
        description="Exact Mobility Database numeric source id (mdb_source_id), e.g. 2140.",
    )
    status: Literal["any", "active", "deprecated", "inactive", "development", "future"] = Field(
        default="any",
        description=(
            "Feed status filter: 'any' (default) or one of active, deprecated, inactive, "
            "development, future."
        ),
    )
    source: Literal["mobility_database", "transitland"] = Field(
        default="mobility_database",
        description=(
            "'mobility_database' (keyless world-wide catalog) or 'transitland' (live "
            "Transitland /feeds search; requires TRANSITLAND_API_KEY and supports only "
            "query/data_type/limit)."
        ),
    )
    limit: int = Field(
        default=DEFAULT_FEED_LIMIT,
        ge=1,
        le=MAX_FEED_LIMIT,
        description=f"Maximum feeds to return (1-{MAX_FEED_LIMIT}, default {DEFAULT_FEED_LIMIT}).",
    )
    offset: int = Field(
        default=0,
        ge=0,
        description="Number of matching feeds to skip for paging (default 0).",
    )
    refresh: bool = Field(
        default=False,
        description="Bypass the cached catalog index/CSV and re-fetch from the sources.",
    )


class TransitNearbyParams(ToolParams):
    place: str | None = Field(
        default=None,
        description=(
            "Place name geocoded with OpenStreetMap Nominatim, e.g. 'Toronto, Ontario', "
            "'San Francisco'. Provide either place OR both lat and lon."
        ),
    )
    lat: float | None = Field(
        default=None,
        ge=-90,
        le=90,
        description="Latitude in decimal degrees, north positive (-90 to 90). Needs lon.",
    )
    lon: float | None = Field(
        default=None,
        ge=-180,
        le=180,
        description="Longitude in decimal degrees, east positive (-180 to 180). Needs lat.",
    )
    radius_m: int = Field(
        default=DEFAULT_RADIUS_M,
        ge=MIN_RADIUS_M,
        le=MAX_RADIUS_M,
        description=(
            f"Search radius in metres ({MIN_RADIUS_M}-{MAX_RADIUS_M}, default "
            f"{DEFAULT_RADIUS_M}); Transitland's maximum is 10 km."
        ),
    )
    limit: int = Field(
        default=DEFAULT_NEARBY_LIMIT,
        ge=1,
        le=MAX_NEARBY_LIMIT,
        description=f"Maximum stops to return, nearest first (1-{MAX_NEARBY_LIMIT}, default {DEFAULT_NEARBY_LIMIT}).",
    )
    routes: bool = Field(
        default=True,
        description="Include the routes that serve each stop (route_stops in Transitland).",
    )
    alerts: bool = Field(
        default=False,
        description="Include current GTFS-RT service alerts attached to each stop.",
    )
    refresh: bool = Field(
        default=False,
        description="Bypass any cached geocode for the place name.",
    )


class TransitDeparturesParams(ToolParams):
    stop: str = Field(
        description=(
            "Stop key. With source='transitland' (default): a Transitland Onestop ID "
            "(e.g. 's-9q9p1bc1td-lakemerritt'), an internal integer id, or "
            "'<feed_onestop_id>:<gtfs_stop_id>'. With source='tfl': a TfL NaPTAN/StopPoint "
            "id (e.g. '940GZZLUKSX', 'HUBKGX') or a station/stop name to resolve via TfL "
            "StopPoint search (e.g. 'Kings Cross')."
        ),
    )
    source: Literal["transitland", "tfl"] = Field(
        default="transitland",
        description=(
            "'transitland' (default; needs TRANSITLAND_API_KEY) or 'tfl' (keyless Transport "
            "for London Unified API; arrivals are live predictions only, and `stop` may be "
            "a NaPTAN stop id or a station name)."
        ),
    )
    limit: int = Field(
        default=DEFAULT_DEPARTURE_LIMIT,
        ge=1,
        le=MAX_DEPARTURE_LIMIT,
        description=f"Maximum departures to return (1-{MAX_DEPARTURE_LIMIT}, default {DEFAULT_DEPARTURE_LIMIT}).",
    )
    next_seconds: int = Field(
        default=DEFAULT_NEXT_SECONDS,
        ge=MIN_NEXT_SECONDS,
        le=MAX_NEXT_SECONDS,
        description=(
            f"Look ahead window in seconds ({MIN_NEXT_SECONDS}-{MAX_NEXT_SECONDS}, default "
            f"{DEFAULT_NEXT_SECONDS}); sent as Transitland's 'next' parameter."
        ),
    )
    route: str | None = Field(
        default=None,
        description=(
            "Optional client-side route filter: route_id or route short name, e.g. '38' "
            "or 'N'. Comma-separated values are OR-ed."
        ),
    )
    relative_date: RelativeDate | None = Field(
        default=None,
        description=(
            "Optional Transitland relative date label (TODAY, TOMORROW, NEXT_FRIDAY, ...). "
            "Omit for Transitland's default (next departures from now)."
        ),
    )
    alerts: bool = Field(
        default=True,
        description=(
            "Include GTFS-RT alerts on the stop and on each departure's route/trip "
            "(Transitland only; TfL arrivals are predictions without alerts)."
        ),
    )


class TransitTtcParams(ToolParams):
    kind: Literal["vehicles", "subway_trips", "bus_trips", "alerts", "bus_alerts"] = Field(
        default="vehicles",
        description=(
            "'vehicles' (surface vehicle positions), 'subway_trips' (subway trip updates), "
            "'bus_trips' (surface trip updates, large), 'alerts' (all TTC alerts) or "
            "'bus_alerts' (surface-only alerts)."
        ),
    )
    route: str | None = Field(
        default=None,
        description=(
            "Route id filter (e.g. '96', '1', '504'); comma-separated values are OR-ed. "
            "Applies to vehicles, trips and alert informed-entity routes."
        ),
    )
    vehicle: str | None = Field(
        default=None,
        description="Vehicle id or label filter (vehicles and trip updates).",
    )
    stop: str | None = Field(
        default=None,
        description="GTFS stop_id filter (vehicles: current stop; trips: any stop_time_update; alerts: informed entity stop).",
    )
    lat: float | None = Field(
        default=None,
        ge=-90,
        le=90,
        description="Latitude for a proximity filter on vehicles (needs lon and radius_km).",
    )
    lon: float | None = Field(
        default=None,
        ge=-180,
        le=180,
        description="Longitude for a proximity filter on vehicles (needs lat and radius_km).",
    )
    radius_km: float = Field(
        default=1.0,
        ge=MIN_RADIUS_KM,
        le=MAX_RADIUS_KM,
        description=(
            f"Radius in kilometres for the vehicle proximity filter "
            f"({MIN_RADIUS_KM}-{MAX_RADIUS_KM:g}, default 1.0)."
        ),
    )
    query: str | None = Field(
        default=None,
        description="Free-text filter for alert kinds (header/description text and ids).",
    )
    active_only: bool = Field(
        default=True,
        description="For alert kinds, keep only alerts active at the current time (default true).",
    )
    limit: int = Field(
        default=DEFAULT_TTC_LIMIT,
        ge=1,
        le=MAX_TTC_LIMIT,
        description=f"Maximum items to return (1-{MAX_TTC_LIMIT}, default {DEFAULT_TTC_LIMIT}).",
    )
    offset: int = Field(
        default=0,
        ge=0,
        description="Number of matching items to skip for paging (default 0).",
    )


class TransitAlertsParams(ToolParams):
    source: Literal["ttc", "transitland", "go", "translink", "tfl"] = Field(
        default="ttc",
        description=(
            "'ttc' (keyless TTC textproto), 'transitland' (a feed's cached alerts snapshot; "
            "needs TRANSITLAND_API_KEY and feed), 'go' (Metrolinx OpenDataAPI), "
            "'translink' (TransLink Open API) or 'tfl' (keyless Transport for London line "
            "statuses for tube/dlr/overground/elizabeth-line/tram/bus)."
        ),
    )
    feed: str | None = Field(
        default=None,
        description=(
            "Transitland feed key (Onestop ID such as 'f-trimet~rt' or integer id); "
            "required when source='transitland'."
        ),
    )
    mode: str | None = Field(
        default=None,
        description=(
            "TfL only: comma-separated modes to query, from tube, dlr, overground, "
            "elizabeth-line, tram, bus. Default 'tube,dlr,overground,elizabeth-line,tram' "
            "(rail modes; add bus explicitly)."
        ),
    )
    route: str | None = Field(
        default=None,
        description="Route id filter across informed entities; comma-separated values are OR-ed.",
    )
    stop: str | None = Field(
        default=None,
        description="Stop id filter across informed entities; comma-separated values are OR-ed.",
    )
    query: str | None = Field(
        default=None,
        description="Free-text filter over alert header/description text, cause/effect and entity ids.",
    )
    active_only: bool = Field(
        default=True,
        description="Keep only alerts active at the current time (default true); false includes expired/future ones.",
    )
    limit: int = Field(
        default=DEFAULT_ALERT_LIMIT,
        ge=1,
        le=MAX_ALERT_LIMIT,
        description=f"Maximum alerts to return (1-{MAX_ALERT_LIMIT}, default {DEFAULT_ALERT_LIMIT}).",
    )
    offset: int = Field(
        default=0,
        ge=0,
        description="Number of matching alerts to skip for paging (default 0).",
    )


class TransitRealtimeParams(ToolParams):
    agency: Literal["go", "stm", "translink"] = Field(
        description=(
            "'go' (GO Transit / Metrolinx OpenDataAPI, GO_API_KEY), 'stm' (Montréal STM "
            "GTFS-RT, STM_API_KEY) or 'translink' (Metro Vancouver, TRANSLINK_API_KEY)."
        ),
    )
    kind: Literal["vehicles", "trip_updates", "alerts"] = Field(
        default="vehicles",
        description="'vehicles', 'trip_updates' or 'alerts'. STM publishes no alerts feed.",
    )
    route: str | None = Field(
        default=None,
        description="Route id filter; comma-separated values are OR-ed.",
    )
    vehicle: str | None = Field(
        default=None,
        description="Vehicle id/label filter (vehicles and trip updates).",
    )
    stop: str | None = Field(
        default=None,
        description="Stop id filter (vehicles current stop, trip stop_time_update, alert informed entity).",
    )
    query: str | None = Field(
        default=None,
        description="Free-text filter for alerts only.",
    )
    active_only: bool = Field(
        default=True,
        description="For alerts, keep only alerts active at the current time (default true).",
    )
    limit: int = Field(
        default=DEFAULT_AGENCY_LIMIT,
        ge=1,
        le=MAX_AGENCY_LIMIT,
        description=f"Maximum items to return (1-{MAX_AGENCY_LIMIT}, default {DEFAULT_AGENCY_LIMIT}).",
    )
    offset: int = Field(
        default=0,
        ge=0,
        description="Number of matching items to skip for paging (default 0).",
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
        "network": "network",
    }.get(exc.kind, "upstream")


def _fetch_details(exc: FetchError) -> dict[str, Any]:
    details: dict[str, Any] = {"reason": _fetch_reason(exc)}
    if isinstance(exc.status, int):
        details["status"] = int(exc.status)
    return details


def _run(services: Services, label: str, fn) -> object:
    try:
        return fn()
    except ValueError as exc:
        return ToolError(_error(services, exc), {"reason": "invalid_arguments"})
    except TransitServiceError as exc:
        return ToolError(_error(services, exc), {"reason": exc.reason})
    except FetchError as exc:
        return ToolError(_error(services, exc), _fetch_details(exc))
    except (Exception, SystemExit) as exc:  # noqa: BLE001 - tool boundary
        logger.error("%s failed (%s)", label, type(exc).__name__)
        return ToolError(f"{label} failed ({type(exc).__name__}).")


def handle_feeds(services: Services, args: TransitFeedsParams) -> object:
    return _run(
        services,
        "Transit feed discovery",
        lambda: TransitService(services).feeds(
            query=args.query,
            country=args.country,
            data_type=args.data_type,
            entity_type=args.entity_type,
            mdb_id=args.mdb_id,
            status=args.status,
            source=args.source,
            limit=args.limit,
            offset=args.offset,
            refresh=args.refresh,
        ),
    )


def handle_nearby(services: Services, args: TransitNearbyParams) -> object:
    return _run(
        services,
        "Transit stop search",
        lambda: TransitService(services).nearby(
            place=args.place,
            lat=args.lat,
            lon=args.lon,
            radius_m=args.radius_m,
            limit=args.limit,
            routes=args.routes,
            alerts=args.alerts,
            refresh=args.refresh,
        ),
    )


def handle_departures(services: Services, args: TransitDeparturesParams) -> object:
    return _run(
        services,
        "Transit departure lookup",
        lambda: TransitService(services).departures(
            stop=args.stop,
            limit=args.limit,
            next_seconds=args.next_seconds,
            route=args.route,
            relative_date=args.relative_date,
            alerts=args.alerts,
            source=args.source,
        ),
    )


def handle_ttc(services: Services, args: TransitTtcParams) -> object:
    return _run(
        services,
        "TTC realtime lookup",
        lambda: TransitService(services).ttc(
            kind=args.kind,
            route=args.route,
            vehicle=args.vehicle,
            stop=args.stop,
            lat=args.lat,
            lon=args.lon,
            radius_km=args.radius_km,
            query=args.query,
            active_only=args.active_only,
            limit=args.limit,
            offset=args.offset,
        ),
    )


def handle_alerts(services: Services, args: TransitAlertsParams) -> object:
    return _run(
        services,
        "Transit alert lookup",
        lambda: TransitService(services).alerts(
            source=args.source,
            feed=args.feed,
            route=args.route,
            stop=args.stop,
            query=args.query,
            active_only=args.active_only,
            limit=args.limit,
            offset=args.offset,
            mode=args.mode,
        ),
    )


def handle_realtime(services: Services, args: TransitRealtimeParams) -> object:
    return _run(
        services,
        "Agency realtime lookup",
        lambda: TransitService(services).realtime(
            agency=args.agency,
            kind=args.kind,
            route=args.route,
            vehicle=args.vehicle,
            stop=args.stop,
            query=args.query,
            active_only=args.active_only,
            limit=args.limit,
            offset=args.offset,
        ),
    )


__all__ = [
    "TransitAlertsParams",
    "TransitDeparturesParams",
    "TransitFeedsParams",
    "TransitNearbyParams",
    "TransitRealtimeParams",
    "TransitTtcParams",
    "handle_alerts",
    "handle_departures",
    "handle_feeds",
    "handle_nearby",
    "handle_realtime",
    "handle_ttc",
]
