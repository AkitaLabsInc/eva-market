"""Parameter models and handlers for the disaster-desk plugin."""
from __future__ import annotations

from hermes_sdk import Services, ToolError, ToolParams
from pydantic import Field

from .store import DisasterError, DisasterStore


class DeclarationsParams(ToolParams):
    state: str | None = Field(
        default=None,
        max_length=40,
        description=(
            "Optional 2-letter US state/DC/territory code (e.g. FL, TX, PR). "
            "OpenFEMA declarations cover US states, DC and territories only."
        ),
    )
    incident_type: str | None = Field(
        default=None,
        max_length=60,
        description=(
            "Optional incident type filter matched with OData substringof() "
            "(e.g. Fire, Flood, Hurricane, Coastal Storm)."
        ),
    )
    since_days: int = Field(
        default=30,
        ge=1,
        le=90,
        description="Declaration date lookback in days (1-90, default 30).",
    )
    limit: int = Field(
        default=15,
        ge=1,
        le=25,
        description="Maximum declarations to return (1-25, default 15).",
    )


class AlertsParams(ToolParams):
    type: str | None = Field(
        default=None,
        max_length=16,
        description=(
            "GDACS event type: EQ (earthquake), TC (tropical cyclone), FL (flood), "
            "VO (volcano), DR (drought), WF (wildfire), or 'all'/omitted for every type."
        ),
    )
    min_alert: str = Field(
        default="Orange",
        max_length=16,
        description="Minimum GDACS alert level to include: Green, Orange (default) or Red.",
    )
    days: int = Field(
        default=30,
        ge=1,
        le=90,
        description="Event date window ending today, in days (1-90, default 30).",
    )
    limit: int = Field(
        default=15,
        ge=1,
        le=25,
        description="Maximum alerts to return (1-25, default 15).",
    )


class ReportsParams(ToolParams):
    query: str | None = Field(
        default=None,
        max_length=120,
        description="Optional ReliefWeb full-text query (query[value]).",
    )
    country: str | None = Field(
        default=None,
        max_length=80,
        description=(
            "Optional country filter: a 3-letter ISO3 code (e.g. SSD) filters "
            "primary_country.iso3; any other text filters country.name."
        ),
    )
    limit: int = Field(
        default=15,
        ge=1,
        le=20,
        description="Maximum ReliefWeb items to return (1-20, default 15).",
    )


class SheltersParams(ToolParams):
    state: str | None = Field(
        default=None,
        max_length=40,
        description="Optional 2-letter US state/DC/territory code (e.g. TN, FL, PR).",
    )
    lat: float | None = Field(
        default=None,
        description="Optional latitude for a radius search (requires lon and radius_km).",
    )
    lon: float | None = Field(
        default=None,
        description="Optional longitude for a radius search (requires lat and radius_km).",
    )
    radius_km: float | None = Field(
        default=None,
        description="Optional search radius in km, 1-500 (requires lat and lon).",
    )
    open_only: bool = Field(
        default=True,
        description=(
            "True (default) queries FEMA NSS layer 0 'Open Shelters'; false queries layer 5 "
            "'Shelter Locations' (mostly CLOSED facilities in the planning registry)."
        ),
    )
    limit: int = Field(
        default=15,
        ge=1,
        le=25,
        description="Maximum shelters to return (1-25, default 15).",
    )


def _error(exc: DisasterError) -> ToolError:
    return ToolError(str(exc), {"reason": exc.reason})


def _store(services: Services) -> DisasterStore:
    return DisasterStore(services)


def status(services: Services) -> object:
    try:
        return _store(services).status()
    except DisasterError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return ToolError(f"Disaster status failed ({type(exc).__name__}).", {"reason": "error"})


def declarations(services: Services, args: DeclarationsParams) -> object:
    try:
        return _store(services).declarations(
            state=args.state,
            incident_type=args.incident_type,
            since_days=args.since_days,
            limit=args.limit,
        )
    except DisasterError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return ToolError(f"Disaster declarations failed ({type(exc).__name__}).", {"reason": "error"})


def alerts(services: Services, args: AlertsParams) -> object:
    try:
        return _store(services).alerts(
            event_type=args.type,
            min_alert=args.min_alert,
            days=args.days,
            limit=args.limit,
        )
    except DisasterError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return ToolError(f"Disaster alerts failed ({type(exc).__name__}).", {"reason": "error"})


def reports(services: Services, args: ReportsParams) -> object:
    try:
        return _store(services).reports(
            query=args.query, country=args.country, limit=args.limit
        )
    except DisasterError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return ToolError(f"Disaster reports failed ({type(exc).__name__}).", {"reason": "error"})


def shelters(services: Services, args: SheltersParams) -> object:
    try:
        return _store(services).shelters(
            state=args.state,
            lat=args.lat,
            lon=args.lon,
            radius_km=args.radius_km,
            open_only=args.open_only,
            limit=args.limit,
        )
    except DisasterError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return ToolError(f"Disaster shelters failed ({type(exc).__name__}).", {"reason": "error"})
