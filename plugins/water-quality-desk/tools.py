"""Parameter models and handlers for the water-quality-desk plugin."""
from __future__ import annotations

from hermes_sdk import Services, ToolError, ToolParams
from pydantic import Field

from .store import WaterQualityStore, WQError


class SearchParams(ToolParams):
    lat: float = Field(
        ge=-90,
        le=90,
        description="Latitude of the search centre (-90..90).",
    )
    lon: float = Field(
        ge=-180,
        le=180,
        description="Longitude of the search centre (-180..180).",
    )
    radius_m: int = Field(
        default=5000,
        ge=1,
        le=25000,
        description="Search radius in metres (1-25000, default 5000).",
    )
    characteristic: str | None = Field(
        default=None,
        max_length=120,
        description=(
            "Optional WQP characteristic name filter (e.g. 'Escherichia coli', 'Nitrate', "
            "'pH'). In wq_search it also fetches recent matching results; in wq_stations it "
            "filters stations that measured it."
        ),
    )
    limit: int = Field(
        default=10,
        ge=1,
        le=25,
        description="Maximum stations (and results in wq_search) to return (1-25, default 10).",
    )


class StationsParams(ToolParams):
    lat: float = Field(
        ge=-90,
        le=90,
        description="Latitude of the search centre (-90..90).",
    )
    lon: float = Field(
        ge=-180,
        le=180,
        description="Longitude of the search centre (-180..180).",
    )
    radius_m: int = Field(
        default=5000,
        ge=1,
        le=25000,
        description="Search radius in metres (1-25000, default 5000).",
    )
    characteristic: str | None = Field(
        default=None,
        max_length=120,
        description="Optional WQP characteristic name filter (e.g. 'Nitrate', 'pH').",
    )
    limit: int = Field(
        default=10,
        ge=1,
        le=25,
        description="Maximum stations to return (1-25, default 10).",
    )


class ResultsParams(ToolParams):
    site_id: str = Field(
        min_length=1,
        max_length=120,
        description=(
            "Exact WQP MonitoringLocationIdentifier (e.g. USGS-01647595), as returned by "
            "wq_stations or wq_search."
        ),
    )
    characteristic: str | None = Field(
        default=None,
        max_length=120,
        description="Optional WQP characteristic name (e.g. 'Escherichia coli', 'Nitrate', 'pH').",
    )
    start_date: str | None = Field(
        default=None,
        max_length=20,
        description="Optional earliest sample date, YYYY-MM-DD (sent to WQP as MM-DD-YYYY).",
    )
    end_date: str | None = Field(
        default=None,
        max_length=20,
        description="Optional latest sample date, YYYY-MM-DD (sent to WQP as MM-DD-YYYY).",
    )
    limit: int = Field(
        default=10,
        ge=1,
        le=25,
        description="Maximum results to return, newest first (1-25, default 10).",
    )


def _error(exc: WQError) -> ToolError:
    return ToolError(str(exc), {"reason": exc.reason})


def _store(services: Services) -> WaterQualityStore:
    return WaterQualityStore(services)


def status(services: Services) -> object:
    try:
        return _store(services).status()
    except WQError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return ToolError(
            f"Water quality status failed ({type(exc).__name__}).", {"reason": "error"}
        )


def search(services: Services, args: SearchParams) -> object:
    try:
        return _store(services).search(
            lat=args.lat,
            lon=args.lon,
            radius_m=args.radius_m,
            characteristic=args.characteristic,
            limit=args.limit,
        )
    except WQError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return ToolError(
            f"Water quality search failed ({type(exc).__name__}).", {"reason": "error"}
        )


def stations(services: Services, args: StationsParams) -> object:
    try:
        return _store(services).stations(
            lat=args.lat,
            lon=args.lon,
            radius_m=args.radius_m,
            characteristic=args.characteristic,
            limit=args.limit,
        )
    except WQError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return ToolError(
            f"Water quality station search failed ({type(exc).__name__}).",
            {"reason": "error"},
        )


def results(services: Services, args: ResultsParams) -> object:
    try:
        return _store(services).results(
            site_id=args.site_id,
            characteristic=args.characteristic,
            start_date=args.start_date,
            end_date=args.end_date,
            limit=args.limit,
        )
    except WQError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return ToolError(
            f"Water quality result lookup failed ({type(exc).__name__}).",
            {"reason": "error"},
        )
