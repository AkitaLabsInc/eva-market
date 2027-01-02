"""Model-facing parameter models and tool handlers for the flightradar plugin."""

from __future__ import annotations

import logging
from typing import Literal

from hermes_sdk import Services, ToolError, ToolParams
from pydantic import Field

from .service import FlightError, FlightService

logger = logging.getLogger(__name__)

SourceChoice = Literal["auto", "adsb.lol", "opensky"]


class NearParams(ToolParams):
    lat: float = Field(
        ge=-90,
        le=90,
        description="Latitude of the centre point in decimal degrees (-90 to 90).",
    )
    lon: float = Field(
        ge=-180,
        le=180,
        description="Longitude of the centre point in decimal degrees (-180 to 180).",
    )
    radius_km: float = Field(
        default=50.0,
        gt=0,
        le=463.0,
        description=(
            "Search radius in kilometres around the point (default 50, max 463 km = 250 nm, "
            "the adsb.lol /v2/point limit)."
        ),
    )
    limit: int = Field(
        default=25,
        ge=1,
        le=200,
        description="Maximum aircraft to return (default 25, max 200), nearest first.",
    )
    source: SourceChoice = Field(
        default="auto",
        description=(
            "'auto' tries adsb.lol first and falls back to OpenSky on failure; 'adsb.lol' or "
            "'opensky' force one source."
        ),
    )


class BoxParams(ToolParams):
    lamin: float = Field(ge=-90, le=90, description="Southern latitude bound in decimal degrees.")
    lomin: float = Field(ge=-180, le=180, description="Western longitude bound in decimal degrees.")
    lamax: float = Field(ge=-90, le=90, description="Northern latitude bound in decimal degrees.")
    lomax: float = Field(ge=-180, le=180, description="Eastern longitude bound in decimal degrees.")
    limit: int = Field(
        default=50,
        ge=1,
        le=200,
        description="Maximum aircraft to return (default 50, max 200).",
    )
    source: SourceChoice = Field(
        default="auto",
        description=(
            "'auto' tries OpenSky first (native bounding-box support) and falls back to adsb.lol "
            "when the box fits inside its 250 nm circle; 'adsb.lol' or 'opensky' force one source."
        ),
    )


class LookupParams(ToolParams):
    hex: str | None = Field(
        default=None,
        description="6-character ICAO 24-bit transponder hex address, e.g. '406947'. Provide exactly one of hex, callsign or registration.",
    )
    callsign: str | None = Field(
        default=None,
        description="Flight callsign without spaces, e.g. 'BAW15'. Provide exactly one of hex, callsign or registration.",
    )
    registration: str | None = Field(
        default=None,
        description="Aircraft registration, e.g. 'G-STBG' or 'N12345'. Provide exactly one of hex, callsign or registration.",
    )
    provider: Literal["adsb", "opensky", "auto"] | None = Field(
        default=None,
        description=(
            "Lookup provider: 'adsb' (adsb.lol only, default unless the flight_provider "
            "setting changes it), 'opensky' (OpenSky state vectors; hex/callsign only — "
            "OpenSky has no registration) or 'auto' (adsb.lol first, OpenSky on failure). "
            "Omit to use the flight_provider setting (default 'adsb')."
        ),
    )


class MilitaryParams(ToolParams):
    lat: float | None = Field(
        default=None,
        ge=-90,
        le=90,
        description="Optional latitude to filter military aircraft around a point; must be paired with lon.",
    )
    lon: float | None = Field(
        default=None,
        ge=-180,
        le=180,
        description="Optional longitude to filter military aircraft around a point; must be paired with lat.",
    )
    radius_km: float | None = Field(
        default=None,
        gt=0,
        le=463.0,
        description="Filter radius in kilometres when lat/lon are given (default 100); omit without lat/lon.",
    )
    limit: int = Field(
        default=50,
        ge=1,
        le=200,
        description="Maximum aircraft to return (default 50, max 200).",
    )


class AirportParams(ToolParams):
    airport: str = Field(
        min_length=1,
        max_length=8,
        description="3-letter IATA or 4-letter ICAO airport code, e.g. 'LHR' or 'EGLL'.",
    )
    radius_km: float = Field(
        default=15.0,
        gt=0,
        le=463.0,
        description="Search radius around the airport in kilometres (default 15, max 463).",
    )
    limit: int = Field(
        default=25,
        ge=1,
        le=200,
        description="Maximum aircraft to return (default 25, max 200).",
    )
    source: SourceChoice = Field(
        default="auto",
        description="'auto' tries adsb.lol first then OpenSky; 'adsb.lol' or 'opensky' force one source.",
    )


def _service(services: Services) -> FlightService:
    return FlightService(services)


def _error(services: Services, exc: BaseException) -> str:
    text = str(exc) or type(exc).__name__
    redaction = getattr(services, "redaction", None)
    if redaction is not None:
        try:
            return redaction.redact(text)
        except Exception:  # noqa: BLE001 - redaction must not mask the error
            return text
    return text


def _tool_error(services: Services, exc: BaseException, name: str) -> ToolError:
    if isinstance(exc, ValueError):
        return ToolError(_error(services, exc), {"reason": "invalid_arguments"})
    if isinstance(exc, FlightError):
        details: dict[str, str | int | float | bool | None] = {"reason": exc.reason}
        if exc.retry_after is not None:
            details["retry_after_seconds"] = int(max(0, round(exc.retry_after)))
        return ToolError(_error(services, exc), details)
    logger.error("%s failed (%s)", name, type(exc).__name__)
    return ToolError(f"Flight request failed ({type(exc).__name__}).")


def handle_near(services: Services, args: NearParams) -> object:
    try:
        return _service(services).near(
            args.lat, args.lon, args.radius_km, args.limit, args.source
        )
    except (ValueError, FlightError) as exc:
        return _tool_error(services, exc, "flights_near")
    except (Exception, SystemExit) as exc:  # noqa: BLE001 - tool boundary
        return _tool_error(services, exc, "flights_near")


def handle_box(services: Services, args: BoxParams) -> object:
    try:
        return _service(services).box(
            args.lamin, args.lomin, args.lamax, args.lomax, args.limit, args.source
        )
    except (ValueError, FlightError) as exc:
        return _tool_error(services, exc, "flights_box")
    except (Exception, SystemExit) as exc:  # noqa: BLE001 - tool boundary
        return _tool_error(services, exc, "flights_box")


def handle_lookup(services: Services, args: LookupParams) -> object:
    try:
        return _service(services).lookup(
            icao_hex=args.hex,
            callsign=args.callsign,
            registration=args.registration,
            provider=args.provider,
        )
    except (ValueError, FlightError) as exc:
        return _tool_error(services, exc, "flight_lookup")
    except (Exception, SystemExit) as exc:  # noqa: BLE001 - tool boundary
        return _tool_error(services, exc, "flight_lookup")


def handle_military(services: Services, args: MilitaryParams) -> object:
    try:
        return _service(services).military(
            lat=args.lat, lon=args.lon, radius_km=args.radius_km, limit=args.limit
        )
    except (ValueError, FlightError) as exc:
        return _tool_error(services, exc, "flights_military")
    except (Exception, SystemExit) as exc:  # noqa: BLE001 - tool boundary
        return _tool_error(services, exc, "flights_military")


def handle_airport(services: Services, args: AirportParams) -> object:
    try:
        return _service(services).airport(
            args.airport, args.radius_km, args.limit, args.source
        )
    except (ValueError, FlightError) as exc:
        return _tool_error(services, exc, "flight_airport")
    except (Exception, SystemExit) as exc:  # noqa: BLE001 - tool boundary
        return _tool_error(services, exc, "flight_airport")
